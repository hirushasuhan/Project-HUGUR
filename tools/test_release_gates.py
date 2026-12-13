#!/usr/bin/env python3
"""Unit and negative-control tests for HUGUR AI release gates and packaging checks."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import package_release  # noqa: E402
import publish_release  # noqa: E402
import release_gates  # noqa: E402


def _write_release_metadata(root: Path, version: str = "1.5.4-beta.1") -> None:
    (root / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    ui_dir = root / "desktop" / "ui"
    ui_dir.mkdir(parents=True, exist_ok=True)
    (ui_dir / "VERSION").write_text(f"{version}\n", encoding="utf-8")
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


class TestCommitChecksGate(unittest.TestCase):
    def test_paginates_check_runs_and_succeeds(self) -> None:
        page1_runs = [
            {"id": i, "name": f"unrelated-{i}", "status": "completed", "conclusion": "success"}
            for i in range(1, 101)
        ]
        page2_runs = [
            {"id": 101, "name": "python-research", "status": "completed", "conclusion": "success"},
            {"id": 102, "name": "rust-core", "status": "completed", "conclusion": "success"},
            {"id": 103, "name": "linux-portability", "status": "completed", "conclusion": "success"},
        ]
        calls: list[str] = []

        def fake_fetch(url: str, token: str) -> dict[str, object]:
            self.assertEqual(token, "tok-test")
            calls.append(url)
            if url.endswith("&page=1"):
                return {"total_count": 103, "check_runs": page1_runs}
            if url.endswith("&page=2"):
                return {"total_count": 103, "check_runs": page2_runs}
            raise AssertionError(f"Unexpected page request: {url}")

        verified = release_gates.verify_commit_checks(
            repo="hirushasuhan/Project-HUGUR",
            sha="abcdef1234567890",
            token="tok-test",
            fetch_json=fake_fetch,
        )
        self.assertEqual(len(calls), 2)
        self.assertEqual(set(verified.keys()), set(release_gates.REQUIRED_CI_CHECKS))

    def test_uses_latest_run_on_reruns(self) -> None:
        runs = [
            {"id": 10, "name": "python-research", "status": "completed", "conclusion": "failure"},
            {"id": 20, "name": "python-research", "status": "completed", "conclusion": "success"},
            {"id": 21, "name": "rust-core", "status": "completed", "conclusion": "success"},
            {"id": 22, "name": "linux-portability", "status": "completed", "conclusion": "success"},
        ]

        verified = release_gates.verify_commit_checks(
            repo="hirushasuhan/Project-HUGUR",
            sha="abcdef1234567890",
            token="tok-test",
            fetch_json=lambda _u, _t: {"total_count": len(runs), "check_runs": runs},
        )
        self.assertEqual(verified["python-research"]["id"], 20)

    def test_fails_closed_when_latest_rerun_regresses_to_queued(self) -> None:
        runs = [
            {"id": 10, "name": "python-research", "status": "completed", "conclusion": "success"},
            {"id": 25, "name": "python-research", "status": "queued", "conclusion": None},
            {"id": 21, "name": "rust-core", "status": "completed", "conclusion": "success"},
            {"id": 22, "name": "linux-portability", "status": "completed", "conclusion": "success"},
        ]
        with self.assertRaises(RuntimeError) as ctx:
            release_gates.verify_commit_checks(
                repo="hirushasuhan/Project-HUGUR",
                sha="abcdef1234567890",
                token="tok-test",
                fetch_json=lambda _u, _t: {"total_count": len(runs), "check_runs": runs},
            )
        self.assertIn("python-research", str(ctx.exception))

    def test_fails_closed_on_missing_queued_neutral_or_failed_checks(self) -> None:
        bad_cases = [
            ("missing", [
                {"id": 1, "name": "python-research", "status": "completed", "conclusion": "success"},
                {"id": 2, "name": "rust-core", "status": "completed", "conclusion": "success"},
            ]),
            ("queued", [
                {"id": 1, "name": "python-research", "status": "completed", "conclusion": "success"},
                {"id": 2, "name": "rust-core", "status": "queued", "conclusion": None},
                {"id": 3, "name": "linux-portability", "status": "completed", "conclusion": "success"},
            ]),
            ("neutral", [
                {"id": 1, "name": "python-research", "status": "completed", "conclusion": "success"},
                {"id": 2, "name": "rust-core", "status": "completed", "conclusion": "neutral"},
                {"id": 3, "name": "linux-portability", "status": "completed", "conclusion": "success"},
            ]),
            ("failure", [
                {"id": 1, "name": "python-research", "status": "completed", "conclusion": "failure"},
                {"id": 2, "name": "rust-core", "status": "completed", "conclusion": "success"},
                {"id": 3, "name": "linux-portability", "status": "completed", "conclusion": "success"},
            ]),
        ]
        for label, runs in bad_cases:
            with self.subTest(case=label):
                with self.assertRaises(RuntimeError):
                    release_gates.verify_commit_checks(
                        repo="hirushasuhan/Project-HUGUR",
                        sha="abcdef1234567890",
                        token="tok-test",
                        fetch_json=lambda _u, _t, r=runs: {"total_count": len(r), "check_runs": r},
                    )

    def test_fails_closed_on_missing_token(self) -> None:
        with self.assertRaises(ValueError):
            release_gates.verify_commit_checks(
                repo="hirushasuhan/Project-HUGUR",
                sha="abcdef1234567890",
                token="",
            )


class TestVersionAlignmentGate(unittest.TestCase):
    def test_repo_versions_are_currently_aligned(self) -> None:
        versions = release_gates.check_version_alignment(REPO_ROOT)
        self.assertEqual(len(set(versions.values())), 1)

    def test_fails_when_any_one_of_four_files_mismatches(self) -> None:
        for target in (
            "VERSION",
            "desktop/ui/VERSION",
            "desktop/src-tauri/Cargo.toml",
            "desktop/src-tauri/tauri.conf.json",
        ):
            with self.subTest(mismatched_file=target):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    _write_release_metadata(root, "2.0.0")
                    if target == "VERSION":
                        (root / "VERSION").write_text("2.0.1\n", encoding="utf-8")
                    elif target == "desktop/ui/VERSION":
                        (root / "desktop" / "ui" / "VERSION").write_text("2.0.1\n", encoding="utf-8")
                    elif target == "desktop/src-tauri/Cargo.toml":
                        (root / "desktop" / "src-tauri" / "Cargo.toml").write_text(
                            '[package]\nname = "hugur-desktop"\nversion = "2.0.1"\n',
                            encoding="utf-8",
                        )
                    elif target == "desktop/src-tauri/tauri.conf.json":
                        (root / "desktop" / "src-tauri" / "tauri.conf.json").write_text(
                            json.dumps({"version": "2.0.1"}),
                            encoding="utf-8",
                        )
                    with self.assertRaises(ValueError) as ctx:
                        release_gates.check_version_alignment(root, "2.0.0")
                    self.assertIn(target, str(ctx.exception))


class TestPackageReleaseGates(unittest.TestCase):
    def _build_mock_repo_and_package(self, root: Path, version: str = "1.5.4-beta.1") -> Path:
        _write_release_metadata(root, version)
        desktop_bin = root / "desktop" / "src-tauri" / "target" / "release" / "hugur-desktop.exe"
        desktop_bin.parent.mkdir(parents=True, exist_ok=True)
        desktop_bin.write_bytes(b"MZ-mock-desktop-binary")
        (root / "desktop" / "ui" / "index.html").write_text("<html></html>", encoding="utf-8")
        out_dir = root / "dist"

        def _fake_build_launcher(out_path: Path) -> Path:
            out_path = Path(out_path)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(b"MZ-mock-launcher-binary")
            return out_path

        with (
            mock.patch.object(package_release, "REPO_ROOT", root),
            mock.patch("packaging.build_launcher.build_launcher", side_effect=_fake_build_launcher),
        ):
            package_release.package_release(version, "beta", out_dir)
        return out_dir

    def test_package_release_fails_on_ui_version_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_release_metadata(root, "1.5.4-beta.1")
            desktop_bin = root / "desktop" / "src-tauri" / "target" / "release" / "hugur-desktop.exe"
            desktop_bin.parent.mkdir(parents=True, exist_ok=True)
            desktop_bin.write_bytes(b"MZ-mock-desktop-binary")
            with mock.patch.object(package_release, "REPO_ROOT", root):
                with self.assertRaises(ValueError) as ctx:
                    package_release.package_release("1.5.5", "stable", root / "dist")
            self.assertIn("desktop/ui/VERSION", str(ctx.exception))

    def test_package_release_smoke_check_passes_and_catches_corruption(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ver = "1.5.4-beta.1"
            out_dir = self._build_mock_repo_and_package(root, ver)

            # Baseline passes
            package_release.smoke_check_release_artifacts(out_dir, ver, "beta")

            # Negative control 1: corrupted SHA256SUMS.txt
            sums_path = out_dir / "SHA256SUMS.txt"
            orig_sums = sums_path.read_text(encoding="utf-8")
            sums_path.write_text("0" * 64 + f"  pai-payload-{ver}-win-x64.zip\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                package_release.smoke_check_release_artifacts(out_dir, ver, "beta")
            sums_path.write_text(orig_sums, encoding="utf-8")

            # Negative control 2: manifest.json sha256 mismatch
            manifest_path = out_dir / "manifest.json"
            orig_manifest = manifest_path.read_text(encoding="utf-8")
            tampered = json.loads(orig_manifest)
            tampered["files"][f"pai-desktop-{ver}-win-x64.zip"]["sha256"] = "f" * 64
            manifest_path.write_text(json.dumps(tampered), encoding="utf-8")
            with self.assertRaises(RuntimeError):
                package_release.smoke_check_release_artifacts(out_dir, ver, "beta")
            manifest_path.write_text(orig_manifest, encoding="utf-8")

            # Negative control 3: corrupted zip archive
            payload_zip = out_dir / f"pai-payload-{ver}-win-x64.zip"
            payload_zip.write_bytes(b"not-a-valid-zip-archive")
            with self.assertRaises(RuntimeError):
                package_release.smoke_check_release_artifacts(out_dir, ver, "beta")

    def test_smoke_check_rejects_zip_missing_required_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            ver = "1.5.4-beta.1"
            for name in (f"pai-payload-{ver}-win-x64.zip", f"pai-desktop-{ver}-win-x64.zip"):
                with zipfile.ZipFile(out_dir / name, "w", zipfile.ZIP_DEFLATED) as zf:
                    zf.writestr("README.txt", "incomplete")
            with self.assertRaises(RuntimeError) as ctx:
                package_release.smoke_check_release_artifacts(out_dir, ver, "beta")
            self.assertIn("missing required entries", str(ctx.exception))


class TestPublishReleasePreflight(unittest.TestCase):
    def _init_temp_git_repo(self, root: Path, version: str = "1.5.4-beta.1") -> None:
        _write_release_metadata(root, version)
        subprocess.run(["git", "init"], cwd=str(root), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(root), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=str(root), check=True, capture_output=True)
        subprocess.run(["git", "add", "."], cwd=str(root), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=str(root), check=True, capture_output=True)

    def test_preflight_passes_on_clean_aligned_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_temp_git_repo(root, "1.5.4-beta.1")
            publish_release.verify_release_preflight("1.5.4-beta.1", repo_root=root)

    def test_preflight_blocks_dirty_working_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_temp_git_repo(root, "1.5.4-beta.1")
            (root / "dirty.txt").write_text("uncommitted", encoding="utf-8")
            with self.assertRaises(SystemExit) as ctx:
                publish_release.verify_release_preflight("1.5.4-beta.1", repo_root=root)
            self.assertIn("dirty", str(ctx.exception).lower())

    def test_preflight_blocks_mismatched_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_temp_git_repo(root, "1.5.4-beta.1")
            with self.assertRaises(SystemExit) as ctx:
                publish_release.verify_release_preflight("9.9.9", repo_root=root)
            self.assertIn("mismatch", str(ctx.exception).lower())


class TestReleaseWorkflowStructure(unittest.TestCase):
    def test_release_workflow_has_two_jobs_environment_and_least_privilege(self) -> None:
        workflow_path = REPO_ROOT / ".github" / "workflows" / "release.yml"
        text = workflow_path.read_text(encoding="utf-8")
        self.assertIn("verify-and-build:", text)
        self.assertIn("publish:", text)
        self.assertNotIn("build-and-release:", text)
        self.assertIn("permissions: {}", text)
        self.assertIn("checks: read", text)
        self.assertIn("contents: read", text)
        self.assertIn("python tools/release_gates.py check-ci", text)
        self.assertIn("python tools/check_secrets.py", text)
        self.assertIn("python tools/release_gates.py check-versions", text)
        self.assertIn("actions/upload-artifact@v4", text)
        self.assertIn("actions/download-artifact@v4", text)
        self.assertIn("environment: release-production", text)
        self.assertIn("needs: verify-and-build", text)
        # Only publish job should have contents: write
        self.assertEqual(text.count("contents: write"), 1)


if __name__ == "__main__":
    unittest.main()
