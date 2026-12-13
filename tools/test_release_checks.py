#!/usr/bin/env python3
"""Unit and negative-control tests for inline release checks, packaging smoke tests, and draft publishing."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import check_release_version  # noqa: E402
import package_release  # noqa: E402
import publish_release  # noqa: E402


def _create_version_fixture(root: Path, version: str = "1.5.4-beta.1") -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    (root / "desktop" / "ui").mkdir(parents=True, exist_ok=True)
    (root / "desktop" / "ui" / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    (root / "desktop" / "src-tauri").mkdir(parents=True, exist_ok=True)
    (root / "desktop" / "src-tauri" / "Cargo.toml").write_text(
        f'[package]\nname = "hugur-desktop"\nversion = "{version}"\nedition = "2021"\n',
        encoding="utf-8",
    )
    (root / "desktop" / "src-tauri" / "tauri.conf.json").write_text(
        json.dumps({"productName": "HUGUR Studio", "version": version}, indent=2),
        encoding="utf-8",
    )


def _create_packaging_fixture(root: Path, version: str = "1.5.4-beta.1") -> None:
    _create_version_fixture(root, version=version)
    desktop_rel = root / "desktop" / "src-tauri" / "target" / "release"
    desktop_rel.mkdir(parents=True, exist_ok=True)
    (desktop_rel / "hugur-desktop.exe").write_bytes(b"MZ-dummy-desktop-binary")

    core_rel = root / "core" / "target" / "release"
    core_rel.mkdir(parents=True, exist_ok=True)
    (core_rel / "hugur-core.exe").write_bytes(b"MZ-dummy-hugur-core")
    (core_rel / "pai-core.exe").write_bytes(b"MZ-dummy-pai-core")

    (root / "desktop" / "ui" / "index.html").write_text("<html></html>\n", encoding="utf-8")
    (root / "desktop" / "bridge_server.py").write_text("# dummy bridge\n", encoding="utf-8")
    (root / "research").mkdir(parents=True, exist_ok=True)
    (root / "research" / "hugur.py").write_text("# dummy cli\n", encoding="utf-8")
    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / "docs" / "CONSTITUTION.md").write_text("# Constitution\n", encoding="utf-8")


def _update_checksums_and_manifest(dist_dir: Path, version: str) -> None:
    payload_name = f"pai-payload-{version}-win-x64.zip"
    desktop_name = f"pai-desktop-{version}-win-x64.zip"
    payload_path = dist_dir / payload_name
    desktop_path = dist_dir / desktop_name
    h_payload = package_release.sha256_file(payload_path)
    h_desktop = package_release.sha256_file(desktop_path)
    (dist_dir / "SHA256SUMS.txt").write_text(
        f"{h_payload}  {payload_name}\n{h_desktop}  {desktop_name}\n",
        encoding="utf-8",
    )
    manifest_path = dist_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"][payload_name] = {"sha256": h_payload, "size": payload_path.stat().st_size}
    manifest["files"][desktop_name] = {"sha256": h_desktop, "size": desktop_path.stat().st_size}
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")


class TestReleaseVersionAlignment(unittest.TestCase):
    def test_repo_versions_are_aligned(self):
        repo_ver = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertEqual(check_release_version.verify_release_versions(repo_ver, repo_root=REPO_ROOT), [])
        self.assertEqual(check_release_version.verify_release_versions(f"v{repo_ver}", repo_root=REPO_ROOT), [])
        self.assertEqual(check_release_version.main(["--version", repo_ver]), 0)

    def test_negative_control_mismatched_cargo_toml(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_version_fixture(root, version="1.5.4-beta.1")
            (root / "desktop" / "src-tauri" / "Cargo.toml").write_text(
                '[package]\nname = "hugur-desktop"\nversion = "1.5.3"\nedition = "2021"\n',
                encoding="utf-8",
            )
            mismatches = check_release_version.verify_release_versions("1.5.4-beta.1", repo_root=root)
            self.assertEqual(len(mismatches), 1)
            self.assertIn("desktop/src-tauri/Cargo.toml", mismatches[0])
            self.assertEqual(
                check_release_version.main(["--version", "1.5.4-beta.1", "--repo-root", str(root)]),
                1,
            )

    def test_negative_control_mismatched_tauri_conf(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_version_fixture(root, version="1.5.4-beta.1")
            (root / "desktop" / "src-tauri" / "tauri.conf.json").write_text(
                json.dumps({"productName": "HUGUR Studio", "version": "1.5.0"}, indent=2),
                encoding="utf-8",
            )
            mismatches = check_release_version.verify_release_versions("1.5.4-beta.1", repo_root=root)
            self.assertEqual(len(mismatches), 1)
            self.assertIn("desktop/src-tauri/tauri.conf.json", mismatches[0])

    def test_negative_control_missing_version_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_version_fixture(root, version="1.5.4-beta.1")
            (root / "desktop" / "ui" / "VERSION").unlink()
            mismatches = check_release_version.verify_release_versions("1.5.4-beta.1", repo_root=root)
            self.assertEqual(len(mismatches), 1)
            self.assertIn("desktop/ui/VERSION", mismatches[0])


def _fake_build_launcher(out_path: Path, *args, **kwargs) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b"MZ-dummy-native-launcher")
    return out_path


class TestPackageReleaseSmokeChecks(unittest.TestCase):
    def setUp(self):
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        import packaging.build_launcher

        patcher = mock.patch.object(packaging.build_launcher, "build_launcher", side_effect=_fake_build_launcher)
        patcher.start()
        self.addCleanup(patcher.stop)
    def test_package_release_passes_smoke_check_on_valid_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            dist = Path(tmp) / "dist"
            _create_packaging_fixture(root, version="1.5.4-beta.1")
            package_release.package_release("1.5.4-beta.1", "beta", dist, repo_root=root)
            self.assertTrue((dist / "pai-payload-1.5.4-beta.1-win-x64.zip").is_file())
            self.assertTrue((dist / "pai-desktop-1.5.4-beta.1-win-x64.zip").is_file())
            self.assertTrue((dist / "manifest.json").is_file())
            self.assertTrue((dist / "SHA256SUMS.txt").is_file())

    def test_negative_control_mismatched_ui_version_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            dist = Path(tmp) / "dist"
            _create_packaging_fixture(root, version="1.5.4-beta.1")
            (root / "desktop" / "ui" / "VERSION").write_text("1.5.3\n", encoding="utf-8")
            with self.assertRaises(ValueError) as ctx:
                package_release.package_release("1.5.4-beta.1", "beta", dist, repo_root=root)
            self.assertIn("desktop/ui/VERSION", str(ctx.exception))

    def test_negative_control_tampered_sha256sums_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            dist = Path(tmp) / "dist"
            _create_packaging_fixture(root, version="1.5.4-beta.1")
            package_release.package_release("1.5.4-beta.1", "beta", dist, repo_root=root)

            checksums_path = dist / "SHA256SUMS.txt"
            tampered = checksums_path.read_text(encoding="utf-8").replace(
                checksums_path.read_text(encoding="utf-8")[:4],
                "0000" if checksums_path.read_text(encoding="utf-8")[:4] != "0000" else "ffff",
                1,
            )
            checksums_path.write_text(tampered, encoding="utf-8")

            with self.assertRaises(ValueError) as ctx:
                package_release.smoke_check_release_artifacts(dist, "1.5.4-beta.1")
            self.assertIn("SHA-256 mismatch", str(ctx.exception))

    def test_negative_control_missing_manifest_in_zip_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            dist = Path(tmp) / "dist"
            _create_packaging_fixture(root, version="1.5.4-beta.1")
            package_release.package_release("1.5.4-beta.1", "beta", dist, repo_root=root)

            payload_zip = dist / "pai-payload-1.5.4-beta.1-win-x64.zip"
            rebuilt_zip = dist / "rebuilt.zip"
            with zipfile.ZipFile(payload_zip, "r") as src, zipfile.ZipFile(rebuilt_zip, "w", zipfile.ZIP_DEFLATED) as dst:
                for info in src.infolist():
                    if info.filename.replace("\\", "/") == "manifest.json":
                        continue
                    dst.writestr(info, src.read(info.filename))
            rebuilt_zip.replace(payload_zip)
            _update_checksums_and_manifest(dist, "1.5.4-beta.1")

            with self.assertRaises(ValueError) as ctx:
                package_release.smoke_check_release_artifacts(dist, "1.5.4-beta.1")
            self.assertIn("manifest.json", str(ctx.exception))

    def test_negative_control_missing_required_binary_in_zip_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            dist = Path(tmp) / "dist"
            _create_packaging_fixture(root, version="1.5.4-beta.1")
            package_release.package_release("1.5.4-beta.1", "beta", dist, repo_root=root)

            payload_zip = dist / "pai-payload-1.5.4-beta.1-win-x64.zip"
            rebuilt_zip = dist / "rebuilt.zip"
            with zipfile.ZipFile(payload_zip, "r") as src, zipfile.ZipFile(rebuilt_zip, "w", zipfile.ZIP_DEFLATED) as dst:
                for info in src.infolist():
                    if info.filename.replace("\\", "/") == "hugur-desktop.exe":
                        continue
                    dst.writestr(info, src.read(info.filename))
            rebuilt_zip.replace(payload_zip)
            _update_checksums_and_manifest(dist, "1.5.4-beta.1")

            with self.assertRaises(ValueError) as ctx:
                package_release.smoke_check_release_artifacts(dist, "1.5.4-beta.1")
            self.assertIn("hugur-desktop.exe", str(ctx.exception))

    def test_negative_control_corrupt_zip_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            dist = Path(tmp) / "dist"
            _create_packaging_fixture(root, version="1.5.4-beta.1")
            package_release.package_release("1.5.4-beta.1", "beta", dist, repo_root=root)

            payload_zip = dist / "pai-payload-1.5.4-beta.1-win-x64.zip"
            payload_zip.write_bytes(b"not-a-valid-zip-archive")
            _update_checksums_and_manifest(dist, "1.5.4-beta.1")

            with self.assertRaises(zipfile.BadZipFile):
                package_release.smoke_check_release_artifacts(dist, "1.5.4-beta.1")


class TestPublishReleaseGuardrails(unittest.TestCase):
    def test_dirty_git_tree_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init"], cwd=str(repo), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
            subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo), check=True)
            (repo / "README.md").write_text("clean\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=str(repo), check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, stdout=subprocess.PIPE)

            # Clean tree passes
            publish_release.check_git_status(repo_root=repo)

            # Dirty tree fails closed with SystemExit
            (repo / "README.md").write_text("modified\n", encoding="utf-8")
            with self.assertRaises(SystemExit) as ctx:
                publish_release.check_git_status(repo_root=repo)
            self.assertIn("uncommitted git changes", str(ctx.exception))

    def test_version_mismatch_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_version_fixture(root, version="1.5.4-beta.1")
            publish_release.check_release_version_alignment("1.5.4-beta.1", repo_root=root)

            with self.assertRaises(SystemExit) as ctx:
                publish_release.check_release_version_alignment("9.9.9", repo_root=root)
            self.assertIn("desktop/src-tauri/Cargo.toml", str(ctx.exception))

    def test_cli_dry_run_exits_nonzero_on_version_mismatch(self):
        proc = subprocess.run(
            [sys.executable, str(TOOLS_DIR / "publish_release.py"), "--version", "9.9.9", "--dry-run"],
            cwd=str(REPO_ROOT),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.assertNotEqual(proc.returncode, 0)


class TestReleaseWorkflowAndDocs(unittest.TestCase):
    def test_release_workflow_runs_inline_checks_and_drafts_first(self):
        wf_path = REPO_ROOT / ".github" / "workflows" / "release.yml"
        text = wf_path.read_text(encoding="utf-8")

        self.assertIn("draft: true", text)
        self.assertNotIn("draft: false", text)

        idx_secrets = text.index("python tools/check_secrets.py")
        idx_version = text.index("python tools/check_release_version.py")
        idx_cargo_test = text.index("cargo test")
        idx_py_tests = text.index("python -m unittest discover -s tests -v")
        idx_build = text.index("cargo build --release")
        idx_package = text.index("python tools/package_release.py")
        idx_release = text.index("softprops/action-gh-release@v2")

        for check_idx in (idx_secrets, idx_version, idx_cargo_test, idx_py_tests):
            self.assertLess(check_idx, idx_build, "Inline verification steps must run before cargo build --release")
            self.assertLess(check_idx, idx_release, "Inline verification steps must run before creating a release")

        self.assertLess(idx_build, idx_package)
        self.assertLess(idx_package, idx_release)

        for asset in (
            "dist/pai-payload-${{ steps.vars.outputs.VERSION }}-win-x64.zip",
            "dist/pai-desktop-${{ steps.vars.outputs.VERSION }}-win-x64.zip",
            "dist/manifest.json",
            "dist/SHA256SUMS.txt",
        ):
            self.assertIn(asset, text)

    def test_agents_md_documents_pre_release_checks_and_draft_promotion(self):
        agents_text = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("check_release_version.py", agents_text)
        self.assertIn("draft: true", agents_text)
        self.assertIn("Publish release", agents_text)


if __name__ == "__main__":
    unittest.main()
