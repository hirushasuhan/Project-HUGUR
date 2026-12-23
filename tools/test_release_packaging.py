#!/usr/bin/env python3
"""
Unit & Negative-Control Tests for Shared Release Artifact Manifest,
Fail-Closed Release Packaging (tools/package_release.py),
Archive Verification Gate (tools/verify_release_archive.py),
and Updater Manifest Consumption (tools/update_installed_desktop_pai.py).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from packaging.build_launcher import CompilerNotFoundError  # noqa: E402
from tools import package_release as pkg_mod  # noqa: E402
from tools import update_installed_desktop_pai as upd_mod  # noqa: E402
from tools import verify_release_archive as ver_mod  # noqa: E402
from tools.finalize_signed_release import finalize_signed_release  # noqa: E402
from tools.sign_exact_manifest import sign_exact_manifest  # noqa: E402


def _write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _create_fake_repo(root: Path) -> None:
    """Builds a minimal synthetic repository tree with all required release artifacts."""
    # Copy real shared artifact manifest
    shutil.copy2(
        REPO_ROOT / "packaging" / "release_artifacts.json",
        _ensure_parent(root / "packaging" / "release_artifacts.json"),
    )
    _write_bytes(root / "packaging" / "update_path.ps1", b"# path helper\n")

    # Desktop & Rust core binaries
    _write_bytes(
        root / "desktop" / "src-tauri" / "target" / "release" / "hugur-desktop.exe",
        b"MZ-desktop-bin",
    )
    _write_bytes(
        root / "core" / "target" / "release" / "hugur-core.exe", b"MZ-hugur-core"
    )
    _write_bytes(root / "core" / "target" / "release" / "pai-core.exe", b"MZ-pai-core")

    # Win32 helpers
    _write_bytes(
        root / "desktop" / "bin" / "pai_folder_picker.exe", b"MZ-folder-picker"
    )
    _write_bytes(root / "desktop" / "bin" / "pai_ui_agent.exe", b"MZ-ui-agent")

    # Desktop python scripts
    for fname in (
        "attachment_vault.py",
        "bridge_server.py",
        "apply_pending_update.py",
        "desktop_launcher.py",
        "launch_desktop.bat",
    ):
        _write_bytes(root / "desktop" / fname, f"# {fname}\n".encode())

    # Canonical version metadata files
    _write_bytes(root / "VERSION", b"1.5.2\n")
    _write_bytes(
        root / "desktop" / "src-tauri" / "Cargo.toml",
        b'[package]\nname = "hugur-desktop"\nversion = "1.5.2"\nedition = "2021"\n',
    )
    _write_bytes(
        root / "desktop" / "src-tauri" / "tauri.conf.json",
        b'{"productName":"HUGUR Studio","version":"1.5.2"}\n',
    )

    # Canonical UI & OpenUI assets
    _write_bytes(root / "desktop" / "ui" / "index.html", b"<html></html>")
    _write_bytes(root / "desktop" / "ui" / "app.js", b"console.log('ok');")
    _write_bytes(root / "desktop" / "ui" / "style.css", b"body {}")
    _write_bytes(root / "desktop" / "ui" / "manifest.json", b'{"name":"HUGUR Studio"}')
    _write_bytes(root / "desktop" / "ui" / "VERSION", b"1.5.2\n")
    _write_bytes(root / "desktop" / "ui" / "assets" / "hugur.ico", b"ICO")
    _write_bytes(
        root / "desktop" / "ui" / "assets" / "openui" / "openui-bundle.min.js",
        b"window.OpenUI={};",
    )
    _write_bytes(
        root / "desktop" / "ui" / "assets" / "openui" / "openui-styles.css",
        b".openui{}",
    )
    _write_bytes(
        root / "desktop" / "ui" / "assets" / "vendor" / "hljs.min.js",
        b"window.hljs={};",
    )
    _write_bytes(
        root / "desktop" / "ui" / "assets" / "vendor" / "katex.min.js",
        b"window.katex={};",
    )
    _write_bytes(
        root / "desktop" / "ui" / "assets" / "vendor" / "katex.min.css",
        b".katex{}",
    )
    _write_bytes(
        root / "desktop" / "ui" / "assets" / "vendor" / "mermaid.min.js",
        b"window.mermaid={};",
    )

    # Research modules and all required research JSON data files
    _write_bytes(root / "research" / "hugur.py", b"print('hugur')\n")
    _write_bytes(root / "research" / "pai.py", b"print('pai')\n")
    manifest = json.loads(
        (root / "packaging" / "release_artifacts.json").read_text(encoding="utf-8")
    )
    for fname in manifest["research_data_files"]:
        _write_bytes(
            root / "research" / fname, json.dumps({"file": fname}).encode("utf-8")
        )

    # Copy real trust.json and CONSTITUTION.md so verify_release_trust_root passes
    shutil.copy2(
        REPO_ROOT / "research" / "trust.json",
        _ensure_parent(root / "research" / "trust.json"),
    )
    shutil.copy2(
        REPO_ROOT / "docs" / "CONSTITUTION.md",
        _ensure_parent(root / "docs" / "CONSTITUTION.md"),
    )


def _ensure_parent(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _fake_build_launcher(out_path: Path, **_kwargs) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b"MZ" + b"\x00" * 600)
    return out_path


def _rewrite_zip_with_modification(
    zip_path: Path,
    *,
    drop: set[str] | None = None,
    replace: dict[str, bytes] | None = None,
    add: dict[str, bytes] | None = None,
) -> None:
    drop = drop or set()
    replace = replace or {}
    add = add or {}
    entries: list[tuple[str, bytes]] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = info.filename.replace("\\", "/")
            if name in drop:
                continue
            data = replace[name] if name in replace else zf.read(info)
            entries.append((name, data))
    for name, data in add.items():
        entries.append((name, data))

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)


class TestSharedArtifactManifest(unittest.TestCase):
    def test_manifest_schema_and_repo_files_in_sync(self):
        manifest_path = REPO_ROOT / "packaging" / "release_artifacts.json"
        self.assertTrue(
            manifest_path.is_file(), "packaging/release_artifacts.json must exist"
        )
        data = json.loads(manifest_path.read_text(encoding="utf-8"))

        research_files = data["research_data_files"]
        self.assertIn("openui_spec.json", research_files)
        self.assertEqual(len(research_files), 12)
        for fname in research_files:
            self.assertTrue(
                (REPO_ROOT / "research" / fname).is_file(),
                f"Missing repo file: research/{fname}",
            )
            self.assertIn(f"research/{fname}", data["required_paths"]["research_data"])

        self.assertIn("bin/hugur.cmd", data["forbidden_paths"])
        self.assertIn("bin/pai.cmd", data["forbidden_paths"])

        rich_vendor_assets = data["required_paths"].get("rich_vendor_assets", [])
        expected_rich_vendor = [
            "ui/assets/vendor/hljs.min.js",
            "ui/assets/vendor/katex.min.js",
            "ui/assets/vendor/katex.min.css",
            "ui/assets/vendor/mermaid.min.js",
            "assets/vendor/hljs.min.js",
            "assets/vendor/katex.min.js",
            "assets/vendor/katex.min.css",
            "assets/vendor/mermaid.min.js",
        ]
        self.assertEqual(rich_vendor_assets, expected_rich_vendor)
        for fname in ("hljs.min.js", "katex.min.js", "katex.min.css", "mermaid.min.js"):
            self.assertTrue(
                (REPO_ROOT / "desktop" / "ui" / "assets" / "vendor" / fname).is_file(),
                f"Missing repo vendor asset: desktop/ui/assets/vendor/{fname}",
            )

        # Built-in fallback in updater must remain synchronized with the manifest
        self.assertEqual(
            set(upd_mod._FALLBACK_RESEARCH_DATA_FILES), set(research_files)
        )


class TestPackageReleaseFailClosed(unittest.TestCase):
    def test_missing_conformance_vector_blocks_release(self):
        with tempfile.TemporaryDirectory() as td:
            fake_repo = Path(td) / "repo"
            out_dir = Path(td) / "dist"
            _create_fake_repo(fake_repo)
            (
                fake_repo / "research" / "conformance" / "tier_policy_vectors.json"
            ).unlink()
            with patch(
                "packaging.build_launcher.build_launcher",
                side_effect=_fake_build_launcher,
            ):
                with self.assertRaisesRegex(
                    FileNotFoundError, "tier_policy_vectors.json"
                ):
                    pkg_mod.package_release(
                        "1.5.2", "stable", out_dir, repo_root=fake_repo
                    )

    def test_missing_attachment_vault_blocks_release(self):
        with tempfile.TemporaryDirectory() as td:
            fake_repo = Path(td) / "repo"
            out_dir = Path(td) / "dist"
            _create_fake_repo(fake_repo)
            (fake_repo / "desktop" / "attachment_vault.py").unlink()
            with patch(
                "packaging.build_launcher.build_launcher",
                side_effect=_fake_build_launcher,
            ):
                with self.assertRaisesRegex(FileNotFoundError, "attachment_vault.py"):
                    pkg_mod.package_release(
                        "1.5.2", "stable", out_dir, repo_root=fake_repo
                    )

    def test_complete_package_succeeds_and_passes_verifier(self):
        with tempfile.TemporaryDirectory() as td:
            fake_repo = Path(td) / "repo"
            out_dir = Path(td) / "dist"
            _create_fake_repo(fake_repo)

            with patch(
                "packaging.build_launcher.build_launcher",
                side_effect=_fake_build_launcher,
            ):
                pkg_mod.package_release("1.5.2", "stable", out_dir, repo_root=fake_repo)

            errors = ver_mod.verify_release_archives(
                "1.5.2", out_dir, fake_repo / "packaging" / "release_artifacts.json"
            )
            self.assertEqual(
                errors, [], f"Expected valid release archive, got errors: {errors}"
            )

            # Verify CLI exit code 0
            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "tools" / "verify_release_archive.py"),
                    "--version",
                    "1.5.2",
                    "--dist-dir",
                    str(out_dir),
                    "--artifact-manifest",
                    str(fake_repo / "packaging" / "release_artifacts.json"),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("[OK]", proc.stdout)

    def test_offline_signature_finalizes_both_archives(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_repo = root / "repo"
            unsigned_dir = root / "unsigned"
            signed_dir = root / "signed"
            _create_fake_repo(fake_repo)
            key = Ed25519PrivateKey.generate()
            raw_key = key.private_bytes(
                serialization.Encoding.Raw,
                serialization.PrivateFormat.Raw,
                serialization.NoEncryption(),
            )
            public = key.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw
            )
            key_path = root / "test-key"
            key_path.write_bytes(raw_key)
            trust_path = fake_repo / "research" / "trust.json"
            trust = json.loads(trust_path.read_text(encoding="utf-8"))
            trust["keys"][0]["public_hex"] = public.hex()
            trust_path.write_text(json.dumps(trust), encoding="utf-8")
            with patch(
                "packaging.build_launcher.build_launcher",
                side_effect=_fake_build_launcher,
            ):
                pkg_mod.package_release(
                    "1.5.2", "stable", unsigned_dir, repo_root=fake_repo
                )

            with zipfile.ZipFile(
                unsigned_dir / "pai-payload-1.5.2-win-x64.zip"
            ) as archive:
                inner = archive.read("manifest.json")
            manifest_path = root / "exact-manifest.json"
            manifest_path.write_bytes(inner)
            signature_path = root / "manifest.sig"
            wrong_key = Ed25519PrivateKey.generate()
            wrong_key_path = root / "wrong-key"
            wrong_key_path.write_bytes(
                wrong_key.private_bytes(
                    serialization.Encoding.Raw,
                    serialization.PrivateFormat.Raw,
                    serialization.NoEncryption(),
                )
            )
            with self.assertRaisesRegex(ValueError, "Signing key does not match"):
                sign_exact_manifest(
                    manifest_path, wrong_key_path, trust_path, signature_path
                )
            self.assertFalse(signature_path.exists())
            sign_exact_manifest(manifest_path, key_path, trust_path, signature_path)
            self.assertEqual(signature_path.stat().st_size, 64)
            with self.assertRaises(FileExistsError):
                sign_exact_manifest(manifest_path, key_path, trust_path, signature_path)

            bad_signature = root / "bad.sig"
            forged = bytearray(signature_path.read_bytes())
            forged[0] ^= 1
            bad_signature.write_bytes(forged)
            with self.assertRaisesRegex(ValueError, "Offline signature does not match"):
                finalize_signed_release(
                    "1.5.2",
                    unsigned_dir,
                    bad_signature,
                    signed_dir,
                    trust_json_path=trust_path,
                    artifact_manifest_path=fake_repo
                    / "packaging"
                    / "release_artifacts.json",
                )
            self.assertFalse(signed_dir.exists())

            finalize_signed_release(
                "1.5.2",
                unsigned_dir,
                signature_path,
                signed_dir,
                trust_json_path=trust_path,
                artifact_manifest_path=fake_repo
                / "packaging"
                / "release_artifacts.json",
            )
            self.assertEqual(
                ver_mod.verify_release_archives(
                    "1.5.2",
                    signed_dir,
                    fake_repo / "packaging" / "release_artifacts.json",
                    require_signed=True,
                    trust_json_path=trust_path,
                ),
                [],
            )
            extracted = root / "extracted"
            with zipfile.ZipFile(
                signed_dir / "pai-desktop-1.5.2-win-x64.zip"
            ) as archive:
                archive.extractall(extracted)
            from research.updater import Updater

            verified = Updater(
                str(fake_repo / "research"),
                str(root / "install"),
                product="pai-desktop",
            ).verify_release(str(extracted), check_rollback=False)
            self.assertEqual(verified.version, "1.5.2")

    def test_fails_closed_when_openui_spec_missing(self):
        with tempfile.TemporaryDirectory() as td:
            fake_repo = Path(td) / "repo"
            out_dir = Path(td) / "dist"
            _create_fake_repo(fake_repo)
            (fake_repo / "research" / "openui_spec.json").unlink()

            with patch(
                "packaging.build_launcher.build_launcher",
                side_effect=_fake_build_launcher,
            ):
                with self.assertRaises(FileNotFoundError) as ctx:
                    pkg_mod.package_release(
                        "1.5.2", "stable", out_dir, repo_root=fake_repo
                    )
            self.assertIn("openui_spec.json", str(ctx.exception))

    def test_fails_closed_when_core_binary_missing(self):
        for core_bin in ("hugur-core.exe", "pai-core.exe"):
            with self.subTest(missing=core_bin):
                with tempfile.TemporaryDirectory() as td:
                    fake_repo = Path(td) / "repo"
                    out_dir = Path(td) / "dist"
                    _create_fake_repo(fake_repo)
                    (fake_repo / "core" / "target" / "release" / core_bin).unlink()

                    with patch(
                        "packaging.build_launcher.build_launcher",
                        side_effect=_fake_build_launcher,
                    ):
                        with self.assertRaises(FileNotFoundError) as ctx:
                            pkg_mod.package_release(
                                "1.5.2", "stable", out_dir, repo_root=fake_repo
                            )
                    self.assertIn(core_bin, str(ctx.exception))

    def test_fails_closed_when_win32_helper_missing(self):
        for helper in ("pai_folder_picker.exe", "pai_ui_agent.exe"):
            with self.subTest(missing=helper):
                with tempfile.TemporaryDirectory() as td:
                    fake_repo = Path(td) / "repo"
                    out_dir = Path(td) / "dist"
                    _create_fake_repo(fake_repo)
                    (fake_repo / "desktop" / "bin" / helper).unlink()

                    with patch(
                        "packaging.build_launcher.build_launcher",
                        side_effect=_fake_build_launcher,
                    ):
                        with self.assertRaises(FileNotFoundError) as ctx:
                            pkg_mod.package_release(
                                "1.5.2", "stable", out_dir, repo_root=fake_repo
                            )
                    self.assertIn(helper, str(ctx.exception))

    def test_fails_closed_when_openui_asset_missing(self):
        with tempfile.TemporaryDirectory() as td:
            fake_repo = Path(td) / "repo"
            out_dir = Path(td) / "dist"
            _create_fake_repo(fake_repo)
            (
                fake_repo
                / "desktop"
                / "ui"
                / "assets"
                / "openui"
                / "openui-bundle.min.js"
            ).unlink()

            with patch(
                "packaging.build_launcher.build_launcher",
                side_effect=_fake_build_launcher,
            ):
                with self.assertRaises(FileNotFoundError) as ctx:
                    pkg_mod.package_release(
                        "1.5.2", "stable", out_dir, repo_root=fake_repo
                    )
            self.assertIn("openui-bundle.min.js", str(ctx.exception))

    def test_fails_closed_when_rich_vendor_asset_missing_or_empty(self):
        for fname in ("hljs.min.js", "katex.min.js", "katex.min.css", "mermaid.min.js"):
            for mode in ("missing", "empty"):
                with self.subTest(asset=fname, mode=mode):
                    with tempfile.TemporaryDirectory() as td:
                        fake_repo = Path(td) / "repo"
                        out_dir = Path(td) / "dist"
                        _create_fake_repo(fake_repo)
                        target = (
                            fake_repo / "desktop" / "ui" / "assets" / "vendor" / fname
                        )
                        if mode == "missing":
                            target.unlink()
                        else:
                            target.write_bytes(b"")

                        with patch(
                            "packaging.build_launcher.build_launcher",
                            side_effect=_fake_build_launcher,
                        ):
                            with self.assertRaises(FileNotFoundError) as ctx:
                                pkg_mod.package_release(
                                    "1.5.2", "stable", out_dir, repo_root=fake_repo
                                )
                        self.assertIn(fname, str(ctx.exception))
                        self.assertIn("desktop/rich_bundle", str(ctx.exception))

    def test_fails_closed_on_native_launcher_compile_error_no_cmd_shim(self):
        with tempfile.TemporaryDirectory() as td:
            fake_repo = Path(td) / "repo"
            out_dir = Path(td) / "dist"
            _create_fake_repo(fake_repo)

            with patch(
                "packaging.build_launcher.build_launcher",
                side_effect=CompilerNotFoundError("No C compiler found on PATH"),
            ):
                with self.assertRaises(CompilerNotFoundError):
                    pkg_mod.package_release(
                        "1.5.2", "stable", out_dir, repo_root=fake_repo
                    )

            staging_bin = out_dir / "pai-desktop-v1.5.2-win-x64" / "bin"
            self.assertFalse(
                (staging_bin / "hugur.cmd").exists(),
                "Must not write hugur.cmd fallback",
            )
            self.assertFalse(
                (staging_bin / "pai.cmd").exists(), "Must not write pai.cmd fallback"
            )


class TestVerifyReleaseArchiveNegativeControls(unittest.TestCase):
    def _build_valid_dist(self, td: str) -> tuple[Path, Path]:
        fake_repo = Path(td) / "repo"
        out_dir = Path(td) / "dist"
        _create_fake_repo(fake_repo)
        with patch(
            "packaging.build_launcher.build_launcher", side_effect=_fake_build_launcher
        ):
            pkg_mod.package_release("1.5.2", "stable", out_dir, repo_root=fake_repo)
        return fake_repo, out_dir

    def _update_outer_digests(self, out_dir: Path, version: str = "1.5.2") -> None:
        payload_name = f"pai-payload-{version}-win-x64.zip"
        desktop_name = f"pai-desktop-{version}-win-x64.zip"
        p_path = out_dir / payload_name
        d_path = out_dir / desktop_name
        p_sha = pkg_mod.sha256_file(p_path)
        d_sha = pkg_mod.sha256_file(d_path)
        manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
        manifest["files"][payload_name] = {
            "sha256": p_sha,
            "size": p_path.stat().st_size,
        }
        manifest["files"][desktop_name] = {
            "sha256": d_sha,
            "size": d_path.stat().st_size,
        }
        (out_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf-8"
        )
        (out_dir / "SHA256SUMS.txt").write_text(
            f"{p_sha}  {payload_name}\n{d_sha}  {desktop_name}\n", encoding="utf-8"
        )

    def test_signed_gate_rejects_missing_signature(self):
        with tempfile.TemporaryDirectory() as td:
            fake_repo, out_dir = self._build_valid_dist(td)
            errors = ver_mod.verify_release_archives(
                "1.5.2",
                out_dir,
                fake_repo / "packaging" / "release_artifacts.json",
                require_signed=True,
            )
            self.assertEqual(
                sum("missing required manifest.sig" in e for e in errors), 2
            )

    def test_rejects_wrong_inner_product_and_constitution_hash(self):
        with tempfile.TemporaryDirectory() as td:
            fake_repo, out_dir = self._build_valid_dist(td)
            archive = out_dir / "pai-payload-1.5.2-win-x64.zip"
            with zipfile.ZipFile(archive) as zf:
                inner = json.loads(zf.read("manifest.json"))
            inner["product"] = "hugur"
            inner["constitution_sha256"] = "0" * 64
            _rewrite_zip_with_modification(
                archive,
                replace={"manifest.json": json.dumps(inner).encode("utf-8")},
            )
            self._update_outer_digests(out_dir)
            errors = ver_mod.verify_release_archives(
                "1.5.2", out_dir, fake_repo / "packaging" / "release_artifacts.json"
            )
            self.assertTrue(
                any(
                    "inner manifest identity or Constitution hash mismatch" in e
                    for e in errors
                ),
                errors,
            )

    def test_rejects_missing_required_file(self):
        with tempfile.TemporaryDirectory() as td:
            fake_repo, out_dir = self._build_valid_dist(td)
            zpath = out_dir / "pai-payload-1.5.2-win-x64.zip"
            _rewrite_zip_with_modification(zpath, drop={"research/openui_spec.json"})
            self._update_outer_digests(out_dir)

            errors = ver_mod.verify_release_archives(
                "1.5.2", out_dir, fake_repo / "packaging" / "release_artifacts.json"
            )
            self.assertTrue(
                any(
                    "missing required artifact: research/openui_spec.json" in e
                    for e in errors
                ),
                f"Expected missing openui_spec.json error, got: {errors}",
            )

    def test_rejects_empty_required_file(self):
        with tempfile.TemporaryDirectory() as td:
            fake_repo, out_dir = self._build_valid_dist(td)
            zpath = out_dir / "pai-desktop-1.5.2-win-x64.zip"
            _rewrite_zip_with_modification(zpath, replace={"bin/pai_ui_agent.exe": b""})
            self._update_outer_digests(out_dir)

            errors = ver_mod.verify_release_archives(
                "1.5.2", out_dir, fake_repo / "packaging" / "release_artifacts.json"
            )
            self.assertTrue(
                any(
                    "required artifact is empty (0 bytes): bin/pai_ui_agent.exe" in e
                    for e in errors
                ),
                f"Expected empty artifact error, got: {errors}",
            )

    def test_rejects_missing_and_empty_rich_vendor_asset(self):
        with tempfile.TemporaryDirectory() as td:
            fake_repo, out_dir = self._build_valid_dist(td)
            zpath = out_dir / "pai-payload-1.5.2-win-x64.zip"
            _rewrite_zip_with_modification(
                zpath,
                drop={"ui/assets/vendor/mermaid.min.js"},
                replace={"assets/vendor/katex.min.css": b""},
            )
            self._update_outer_digests(out_dir)

            errors = ver_mod.verify_release_archives(
                "1.5.2", out_dir, fake_repo / "packaging" / "release_artifacts.json"
            )
            self.assertTrue(
                any(
                    "missing required artifact: ui/assets/vendor/mermaid.min.js" in e
                    for e in errors
                ),
                f"Expected missing mermaid.min.js error, got: {errors}",
            )
            self.assertTrue(
                any(
                    "required artifact is empty (0 bytes): assets/vendor/katex.min.css"
                    in e
                    for e in errors
                ),
                f"Expected empty katex.min.css error, got: {errors}",
            )

    def test_rejects_forbidden_cmd_shims(self):
        with tempfile.TemporaryDirectory() as td:
            fake_repo, out_dir = self._build_valid_dist(td)
            zpath = out_dir / "pai-payload-1.5.2-win-x64.zip"
            _rewrite_zip_with_modification(
                zpath, add={"bin/hugur.cmd": b"@echo off\r\n"}
            )
            self._update_outer_digests(out_dir)

            errors = ver_mod.verify_release_archives(
                "1.5.2", out_dir, fake_repo / "packaging" / "release_artifacts.json"
            )
            self.assertTrue(
                any(
                    "forbidden fallback artifact present: bin/hugur.cmd" in e
                    for e in errors
                ),
                f"Expected forbidden shim error, got: {errors}",
            )

    def test_rejects_inner_manifest_hash_tampering(self):
        with tempfile.TemporaryDirectory() as td:
            fake_repo, out_dir = self._build_valid_dist(td)
            zpath = out_dir / "pai-desktop-1.5.2-win-x64.zip"
            _rewrite_zip_with_modification(
                zpath, replace={"research/openui_spec.json": b'{"tampered": true}'}
            )
            self._update_outer_digests(out_dir)

            errors = ver_mod.verify_release_archives(
                "1.5.2", out_dir, fake_repo / "packaging" / "release_artifacts.json"
            )
            self.assertTrue(
                any(
                    "SHA-256 mismatch for research/openui_spec.json" in e
                    for e in errors
                ),
                f"Expected inner SHA-256 mismatch error, got: {errors}",
            )

    def test_rejects_outer_manifest_and_sha256sums_mismatch_cli(self):
        with tempfile.TemporaryDirectory() as td:
            fake_repo, out_dir = self._build_valid_dist(td)
            # Tamper outer manifest.json and SHA256SUMS.txt
            manifest = json.loads(
                (out_dir / "manifest.json").read_text(encoding="utf-8")
            )
            manifest["files"]["pai-payload-1.5.2-win-x64.zip"]["sha256"] = "0" * 64
            (out_dir / "manifest.json").write_text(
                json.dumps(manifest, indent=2), encoding="utf-8"
            )
            (out_dir / "SHA256SUMS.txt").write_text(
                f"{'f' * 64}  pai-payload-1.5.2-win-x64.zip\n"
                f"{'f' * 64}  pai-desktop-1.5.2-win-x64.zip\n",
                encoding="utf-8",
            )

            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "tools" / "verify_release_archive.py"),
                    "--version",
                    "1.5.2",
                    "--dist-dir",
                    str(out_dir),
                    "--artifact-manifest",
                    str(fake_repo / "packaging" / "release_artifacts.json"),
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("Outer manifest.json SHA-256 mismatch", proc.stderr)
            self.assertIn("SHA256SUMS.txt mismatch", proc.stderr)


class TestUpdaterManifestLoading(unittest.TestCase):
    def test_update_installed_desktop_reads_manifest_and_falls_back(self):
        with tempfile.TemporaryDirectory() as td:
            repo_dir = Path(td) / "repo"
            manifest_path = repo_dir / "packaging" / "release_artifacts.json"
            manifest_path.parent.mkdir(parents=True, exist_ok=True)
            manifest_path.write_text(
                json.dumps(
                    {
                        "format": 1,
                        "research_data_files": [
                            "openui_spec.json",
                            "new_catalog.json",
                            "conformance/tier_policy_vectors.json",
                            "../outside.json",
                            "conformance/../outside.json",
                            "C:/outside.json",
                        ],
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                upd_mod._load_research_data_files(repo_dir),
                (
                    "openui_spec.json",
                    "new_catalog.json",
                    "conformance/tier_policy_vectors.json",
                ),
            )

            empty_repo = Path(td) / "empty_repo"
            empty_repo.mkdir(parents=True, exist_ok=True)
            self.assertEqual(
                upd_mod._load_research_data_files(empty_repo),
                upd_mod._FALLBACK_RESEARCH_DATA_FILES,
            )


if __name__ == "__main__":
    unittest.main()
