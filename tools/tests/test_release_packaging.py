#!/usr/bin/env python3
"""
Unit & Negative-Control Tests for Shared Release Artifact Manifest,
Fail-Closed Release Packaging (tools/package_release.py),
Archive Verification Gate (tools/verify_release_archive.py),
and Updater Manifest Consumption (tools/update_installed_desktop_pai.py).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

REPO_ROOT = Path(__file__).resolve().parents[2]

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401

from packaging.build_launcher import CompilerNotFoundError  # noqa: E402
from packaging.build_portable_zip import (  # noqa: E402
    FIXED_ZIP_DATETIME,
    create_deterministic_zip,
)
from tools import package_release as pkg_mod  # noqa: E402
from tools import update_installed_desktop_pai as upd_mod  # noqa: E402
from tools import verify_release_archive as ver_mod  # noqa: E402
from tools.check_release_version import semver_to_pep440  # noqa: E402
from tools.finalize_signed_release import finalize_signed_release  # noqa: E402
from tools.sign_exact_manifest import sign_exact_manifest  # noqa: E402


def _write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _create_fake_repo(root: Path, version: str = "1.5.2") -> None:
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

    # Desktop python scripts and modular bridge package
    for fname in (
        "attachment_vault.py",
        "bridge_server.py",
        "apply_pending_update.py",
        "desktop_launcher.py",
        "launch_desktop.bat",
    ):
        _write_bytes(root / "desktop" / fname, f"# {fname}\n".encode())
    for bfile in (
        "__init__.py",
        "router.py",
        "handler.py",
        "routes/__init__.py",
    ):
        _write_bytes(
            root / "desktop" / "bridge" / bfile,
            f"# bridge/{bfile}\n".encode(),
        )

    # Canonical version metadata files
    _write_bytes(root / "VERSION", f"{version}\n".encode())
    _write_bytes(
        root / "pyproject.toml",
        f'[project]\nname = "hugur-ai"\nversion = "{semver_to_pep440(version)}"\n'.encode(),
    )
    _write_bytes(
        root / "desktop" / "src-tauri" / "Cargo.toml",
        (
            f'[package]\nname = "hugur-desktop"\nversion = "{version}"\nedition = "2021"\n'
        ).encode(),
    )
    _write_bytes(
        root / "desktop" / "src-tauri" / "tauri.conf.json",
        f'{{"productName":"HUGUR Studio","version":"{version}"}}\n'.encode(),
    )

    # Canonical UI & OpenUI assets
    _write_bytes(
        root / "desktop" / "ui" / "index.html",
        f'<html><body><strong id="update-status-title">HUGUR Studio is Up to Date (v{version})</strong></body></html>'.encode(),
    )
    _write_bytes(root / "desktop" / "ui" / "app.js", b"console.log('ok');")
    _write_bytes(
        root / "desktop" / "ui" / "modules" / "main.js",
        b"export const LOADED_UI_MODULES = [];\n",
    )
    _write_bytes(
        root / "desktop" / "ui" / "modules" / "compat" / "globals.js",
        b"export function registerCompatGlobals() {}\n",
    )
    _write_bytes(
        root / "desktop" / "ui" / "styles" / "views" / "chat.css",
        b"@layer views { .chat-view { display: flex; } }\n",
    )
    _write_bytes(root / "desktop" / "ui" / "style.css", b"body {}")
    _write_bytes(root / "desktop" / "ui" / "manifest.json", b'{"name":"HUGUR Studio"}')
    _write_bytes(root / "desktop" / "ui" / "VERSION", f"{version}\n".encode())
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

    def test_modular_bridge_and_ui_staged_without_pycache(self):
        with tempfile.TemporaryDirectory() as td:
            fake_repo = Path(td) / "repo"
            out_dir = Path(td) / "dist"
            _create_fake_repo(fake_repo)
            # Inject stray __pycache__ / .pyc files in source tree; packager must exclude them
            _write_bytes(
                fake_repo
                / "desktop"
                / "bridge"
                / "__pycache__"
                / "router.cpython-312.pyc",
                b"bytecode",
            )
            _write_bytes(
                fake_repo / "desktop" / "ui" / "modules" / "__pycache__" / "stale.pyc",
                b"bytecode",
            )
            with patch(
                "packaging.build_launcher.build_launcher",
                side_effect=_fake_build_launcher,
            ):
                pkg_mod.package_release("1.5.2", "stable", out_dir, repo_root=fake_repo)

            payload_zip = out_dir / "pai-payload-1.5.2-win-x64.zip"
            with zipfile.ZipFile(payload_zip, "r") as zf:
                names = {info.filename.replace("\\", "/") for info in zf.infolist()}
            self.assertIn("bridge/__init__.py", names)
            self.assertIn("bridge/router.py", names)
            self.assertIn("bridge/handler.py", names)
            self.assertIn("ui/modules/main.js", names)
            self.assertIn("ui/modules/compat/globals.js", names)
            self.assertIn("ui/styles/views/chat.css", names)
            self.assertFalse(
                any("__pycache__" in n or n.endswith((".pyc", ".pyo")) for n in names),
                f"Unexpected bytecode entries in release archive: {sorted(names)}",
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
                check=False,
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

    def test_rejects_prerelease_version_on_stable_channel(self):
        with tempfile.TemporaryDirectory() as td:
            fake_repo = Path(td) / "repo"
            out_dir = Path(td) / "dist"
            _create_fake_repo(fake_repo, version="1.5.4-beta.9")

            with patch(
                "packaging.build_launcher.build_launcher",
                side_effect=_fake_build_launcher,
            ):
                with self.assertRaisesRegex(
                    ValueError,
                    r"Prerelease version '1\.5\.4-beta\.9' cannot use channel 'stable'",
                ):
                    pkg_mod.package_release(
                        "1.5.4-beta.9", "stable", out_dir, repo_root=fake_repo
                    )

            self.assertFalse(
                (out_dir / "pai-payload-1.5.4-beta.9-win-x64.zip").exists()
            )

    def test_rejects_invalid_release_channel(self):
        for bad_channel in ("nightly", "", "STABLE"):
            with self.subTest(channel=bad_channel):
                with tempfile.TemporaryDirectory() as td:
                    fake_repo = Path(td) / "repo"
                    out_dir = Path(td) / "dist"
                    _create_fake_repo(fake_repo, version="1.5.2")

                    with patch(
                        "packaging.build_launcher.build_launcher",
                        side_effect=_fake_build_launcher,
                    ):
                        with self.assertRaisesRegex(
                            ValueError, r"Invalid release channel"
                        ):
                            pkg_mod.package_release(
                                "1.5.2", bad_channel, out_dir, repo_root=fake_repo
                            )

    def test_prerelease_beta_passes_and_smoke_test_rejects_tampered_channel(self):
        with tempfile.TemporaryDirectory() as td:
            fake_repo = Path(td) / "repo"
            out_dir = Path(td) / "dist"
            _create_fake_repo(fake_repo, version="1.5.4-beta.9")

            with patch(
                "packaging.build_launcher.build_launcher",
                side_effect=_fake_build_launcher,
            ):
                pkg_mod.package_release(
                    "1.5.4-beta.9", "beta", out_dir, repo_root=fake_repo
                )

            manifest_path = out_dir / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest.get("channel"), "beta")

            for bad_channel in ("stable", "nightly"):
                with self.subTest(tampered_channel=bad_channel):
                    manifest["channel"] = bad_channel
                    manifest_path.write_text(
                        json.dumps(manifest, indent=2), encoding="utf-8"
                    )
                    with self.assertRaises(ValueError):
                        pkg_mod.smoke_test_release("1.5.4-beta.9", out_dir)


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
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("Outer manifest.json SHA-256 mismatch", proc.stderr)
            self.assertIn("SHA256SUMS.txt mismatch", proc.stderr)

    def test_rejects_prerelease_outer_manifest_with_stable_channel(self):
        with tempfile.TemporaryDirectory() as td:
            fake_repo = Path(td) / "repo"
            out_dir = Path(td) / "dist"
            _create_fake_repo(fake_repo, version="1.5.4-beta.9")
            with patch(
                "packaging.build_launcher.build_launcher",
                side_effect=_fake_build_launcher,
            ):
                pkg_mod.package_release(
                    "1.5.4-beta.9", "beta", out_dir, repo_root=fake_repo
                )

            manifest_path = out_dir / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["channel"] = "stable"
            manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

            errors = ver_mod.verify_release_archives(
                "1.5.4-beta.9",
                out_dir,
                fake_repo / "packaging" / "release_artifacts.json",
            )
            self.assertTrue(
                any(
                    "channel 'stable' is invalid for prerelease version '1.5.4-beta.9'"
                    in e
                    for e in errors
                ),
                f"Expected prerelease/stable channel mismatch error, got: {errors}",
            )

    def test_rejects_outer_manifest_with_invalid_or_missing_channel(self):
        for bad_channel in ("nightly", None):
            with self.subTest(channel=bad_channel):
                with tempfile.TemporaryDirectory() as td:
                    fake_repo, out_dir = self._build_valid_dist(td)
                    manifest_path = out_dir / "manifest.json"
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                    if bad_channel is None:
                        manifest.pop("channel", None)
                    else:
                        manifest["channel"] = bad_channel
                    manifest_path.write_text(
                        json.dumps(manifest, indent=2), encoding="utf-8"
                    )

                    errors = ver_mod.verify_release_archives(
                        "1.5.2",
                        out_dir,
                        fake_repo / "packaging" / "release_artifacts.json",
                    )
                    self.assertTrue(
                        any(
                            "Outer manifest.json has invalid channel" in e
                            for e in errors
                        ),
                        f"Expected invalid channel error, got: {errors}",
                    )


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

    def test_update_installed_desktop_falls_back_on_malformed_json_and_uses_required_paths(
        self,
    ):
        with tempfile.TemporaryDirectory() as td:
            bad_repo = Path(td) / "bad_repo"
            bad_manifest = bad_repo / "packaging" / "release_artifacts.json"
            bad_manifest.parent.mkdir(parents=True, exist_ok=True)
            bad_manifest.write_text("{invalid json", encoding="utf-8")
            with self.assertLogs(upd_mod._log, level="WARNING") as cm:
                result = upd_mod._load_research_data_files(bad_repo)
            self.assertEqual(result, upd_mod._FALLBACK_RESEARCH_DATA_FILES)
            self.assertTrue(any("Could not parse" in msg for msg in cm.output))

            fallback_req_repo = Path(td) / "req_repo"
            req_manifest = fallback_req_repo / "packaging" / "release_artifacts.json"
            req_manifest.parent.mkdir(parents=True, exist_ok=True)
            req_manifest.write_text(
                json.dumps(
                    {
                        "required_paths": {
                            "research_data": [
                                "research/trust.json",
                                "research/../escape.json",
                                "research/conformance/tier_policy_vectors.json",
                                "other/ignored.json",
                            ]
                        }
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                upd_mod._load_research_data_files(fallback_req_repo),
                ("trust.json", "conformance/tier_policy_vectors.json"),
            )


class TestReleaseManifestModule(unittest.TestCase):
    def test_release_manifest_uses_stdlib_only(self):
        import ast

        def _non_stdlib_imports(path: Path) -> set[str]:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            imported_roots: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        imported_roots.add(alias.name.split(".", 1)[0])
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported_roots.add(node.module.split(".", 1)[0])
            return imported_roots - sys.stdlib_module_names

        manifest_non_stdlib = _non_stdlib_imports(
            REPO_ROOT / "tools" / "release_manifest.py"
        ) - {"tools", "hash_utils"}
        self.assertEqual(
            manifest_non_stdlib,
            set(),
            f"tools/release_manifest.py must use stdlib (+ tools.hash_utils) only, found: {sorted(manifest_non_stdlib)}",
        )
        hash_utils_non_stdlib = _non_stdlib_imports(
            REPO_ROOT / "tools" / "hash_utils.py"
        )
        self.assertEqual(
            hash_utils_non_stdlib,
            set(),
            f"tools/hash_utils.py must use stdlib only, found: {sorted(hash_utils_non_stdlib)}",
        )

    def test_manifest_immutability_and_flattening(self):
        from tools import release_manifest as rm_mod

        manifest = rm_mod.load_release_artifact_manifest(
            REPO_ROOT / "packaging" / "release_artifacts.json",
            require_forbidden_paths=True,
            strict_entries=True,
        )
        with self.assertRaises(AttributeError):
            manifest.forbidden_paths = ()  # type: ignore[misc]
        with self.assertRaises(TypeError):
            manifest.required_paths["new_group"] = ()  # type: ignore[index]

        flat_without = rm_mod.flatten_required_paths(
            manifest, include_research_data=False
        )
        flat_with = rm_mod.flatten_required_paths(manifest, include_research_data=True)
        self.assertEqual(
            flat_without, pkg_mod.flatten_required_paths(manifest.to_dict())
        )
        for fname in manifest.research_data_files:
            self.assertIn(f"research/{fname}", flat_with)

    def test_strict_validation_and_domain_exception_wrapping(self):
        from tools import release_manifest as rm_mod

        with tempfile.TemporaryDirectory() as td:
            bad_manifest = Path(td) / "release_artifacts.json"
            bad_manifest.write_text(
                json.dumps(
                    {
                        "research_data_files": ["trust.json"],
                        "required_paths": {"broken_group": "not-a-list"},
                        "forbidden_paths": [],
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                rm_mod.load_release_artifact_manifest(bad_manifest, strict_entries=True)

            with self.assertRaises(ver_mod.ReleaseVerificationError):
                ver_mod._load_artifact_manifest(Path(td) / "missing.json")

            with self.assertRaises(FileNotFoundError):
                pkg_mod.load_artifact_manifest(Path(td) / "missing_repo")

    def test_parse_sha256sums_binary_marker_spaces_and_negative_controls(self):
        from tools import release_manifest as rm_mod

        valid_hex = "a" * 64
        upper_hex = "B" * 64
        with tempfile.TemporaryDirectory() as td:
            sums_path = Path(td) / "SHA256SUMS.txt"
            sums_path.write_text(
                f"{valid_hex} *pai-payload-1.5.2-win-x64.zip\n"
                f"{upper_hex}  file with spaces.zip\n"
                "\n",
                encoding="utf-8",
            )
            parsed = rm_mod.parse_sha256sums(sums_path)
            self.assertEqual(
                parsed,
                {
                    "pai-payload-1.5.2-win-x64.zip": valid_hex,
                    "file with spaces.zip": upper_hex.lower(),
                },
            )
            self.assertEqual(ver_mod._parse_sha256sums(sums_path), parsed)

            for label, bad_line in (
                ("non_hex_64_chars", f"{'g' * 64}  archive.zip\n"),
                ("missing_filename", f"{valid_hex}\n"),
                ("star_only_filename", f"{valid_hex} *\n"),
            ):
                with self.subTest(case=label):
                    bad_sums = Path(td) / f"{label}.txt"
                    bad_sums.write_text(bad_line, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        rm_mod.parse_sha256sums(bad_sums)

    def test_package_smoke_test_accepts_binary_marker_and_rejects_non_hex(self):
        with tempfile.TemporaryDirectory() as td:
            fake_repo = Path(td) / "repo"
            out_dir = Path(td) / "dist"
            _create_fake_repo(fake_repo)
            with patch(
                "packaging.build_launcher.build_launcher",
                side_effect=_fake_build_launcher,
            ):
                pkg_mod.package_release("1.5.2", "stable", out_dir, repo_root=fake_repo)

            sums_path = out_dir / "SHA256SUMS.txt"
            original_lines = sums_path.read_text(encoding="utf-8").splitlines()
            binary_marker_lines = [
                f"{line.split()[0]} *{line.split()[1]}"
                for line in original_lines
                if line.strip()
            ]
            sums_path.write_text(
                "\n".join(binary_marker_lines) + "\n", encoding="utf-8"
            )
            pkg_mod.smoke_test_release("1.5.2", out_dir)

            sums_path.write_text(
                f"{'z' * 64}  pai-payload-1.5.2-win-x64.zip\n"
                f"{'z' * 64}  pai-desktop-1.5.2-win-x64.zip\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "Invalid SHA-256 hex"):
                pkg_mod.smoke_test_release("1.5.2", out_dir)

    def test_sha256_file_parity_across_release_tools(self):
        from tools import release_manifest as rm_mod

        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "sample.bin"
            sample.write_bytes(b"hugur-release-manifest-parity" * 1024)
            expected = rm_mod.sha256_file(sample)
            self.assertEqual(pkg_mod.sha256_file(sample), expected)
            self.assertEqual(ver_mod._sha256_file(sample), expected)
            self.assertIs(pkg_mod.sha256_file, rm_mod.sha256_file)


class TestReleaseZipDeterminism(unittest.TestCase):
    def test_create_deterministic_zip_sidecar_toggle_and_create_system(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            _write_bytes(src / "b" / "note.txt", b"hello\n")
            _write_bytes(src / "a" / "run.exe", b"MZ-bin")

            zip_default = root / "out_default.zip"
            _, digest_default, count_default = create_deterministic_zip(
                src, zip_default
            )
            self.assertEqual(count_default, 2)
            self.assertTrue(zip_default.with_suffix(".zip.sha256").is_file())

            zip_no_sidecar = root / "out_no_sidecar.zip"
            _, digest_no_sidecar, count_no_sidecar = create_deterministic_zip(
                src, zip_no_sidecar, write_checksum_file=False
            )
            self.assertEqual(count_no_sidecar, 2)
            self.assertFalse(zip_no_sidecar.with_suffix(".zip.sha256").exists())
            self.assertEqual(digest_default, digest_no_sidecar)
            self.assertEqual(zip_default.read_bytes(), zip_no_sidecar.read_bytes())

            with zipfile.ZipFile(zip_no_sidecar, "r") as zf:
                infos = zf.infolist()
                self.assertEqual(
                    [info.filename for info in infos], ["a/run.exe", "b/note.txt"]
                )
                for info in infos:
                    self.assertEqual(info.date_time, FIXED_ZIP_DATETIME)
                    self.assertEqual(info.create_system, 3)

    def test_make_zip_is_deterministic_across_mtime_shifts_and_skips_sidecar(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "staging"
            files = {
                "z_dir/readme.txt": b"readme",
                "a_dir/tool.exe": b"MZ-tool",
                "a_dir/install.bat": b"@echo off\r\n",
                "m_dir/script.sh": b"#!/bin/sh\n",
                "manifest.json": b'{"format": 1}\n',
            }
            for rel, payload in files.items():
                _write_bytes(src / rel, payload)

            zip_a = root / "release_a.zip"
            pkg_mod.make_zip(src, zip_a)

            # Shift mtimes across all files to simulate a rebuild at a later time
            shifted_ts = 1_800_000_123
            for idx, rel in enumerate(sorted(files)):
                ts = shifted_ts + idx * 17
                os.utime(src / rel, (ts, ts))

            zip_b = root / "release_b.zip"
            pkg_mod.make_zip(src, zip_b)

            self.assertEqual(pkg_mod.sha256_file(zip_a), pkg_mod.sha256_file(zip_b))
            self.assertEqual(zip_a.read_bytes(), zip_b.read_bytes())
            self.assertFalse(zip_a.with_suffix(".zip.sha256").exists())
            self.assertFalse(zip_b.with_suffix(".zip.sha256").exists())

            with zipfile.ZipFile(zip_a, "r") as zf:
                infos = zf.infolist()
                names = [info.filename for info in infos]
                self.assertEqual(names, sorted(names))
                for info in infos:
                    self.assertEqual(info.date_time, FIXED_ZIP_DATETIME)
                    self.assertEqual(info.create_system, 3)
                    self.assertEqual(info.compress_type, zipfile.ZIP_DEFLATED)
                    expected_mode = (
                        0o755
                        if info.filename.endswith((".exe", ".bat", ".sh"))
                        else 0o644
                    )
                    self.assertEqual(info.external_attr, expected_mode << 16)

    def test_package_release_uses_utc_release_date_and_no_sidecar_checksums(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_repo = root / "repo"
            out_dir = root / "dist"
            _create_fake_repo(fake_repo)

            utc_struct = time.struct_time((2026, 3, 15, 0, 5, 0, 6, 74, 0))
            local_struct = time.struct_time((2026, 3, 14, 17, 5, 0, 5, 73, 0))

            with (
                patch(
                    "packaging.build_launcher.build_launcher",
                    side_effect=_fake_build_launcher,
                ),
                patch("tools.package_release.time.gmtime", return_value=utc_struct),
                patch(
                    "tools.package_release.time.localtime", return_value=local_struct
                ),
            ):
                pkg_mod.package_release("1.5.2", "stable", out_dir, repo_root=fake_repo)

            outer_manifest = json.loads(
                (out_dir / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(outer_manifest["release_date"], "2026-03-15")
            self.assertEqual(list(out_dir.glob("*.sha256")), [])

            for zip_name in (
                "pai-payload-1.5.2-win-x64.zip",
                "pai-desktop-1.5.2-win-x64.zip",
            ):
                with zipfile.ZipFile(out_dir / zip_name, "r") as zf:
                    for info in zf.infolist():
                        self.assertEqual(info.date_time, FIXED_ZIP_DATETIME)
                        self.assertEqual(info.create_system, 3)

    def test_finalize_signed_release_is_deterministic_across_clock_times(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_repo = root / "repo"
            unsigned_dir = root / "unsigned"
            signed_dir_1 = root / "signed_1"
            signed_dir_2 = root / "signed_2"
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
            sign_exact_manifest(manifest_path, key_path, trust_path, signature_path)

            artifact_manifest_path = fake_repo / "packaging" / "release_artifacts.json"
            t1 = time.struct_time((2026, 4, 1, 10, 0, 0, 2, 91, 0))
            t2 = time.struct_time((2026, 4, 2, 23, 59, 58, 3, 92, 0))

            with patch("time.localtime", return_value=t1):
                finalize_signed_release(
                    "1.5.2",
                    unsigned_dir,
                    signature_path,
                    signed_dir_1,
                    trust_json_path=trust_path,
                    artifact_manifest_path=artifact_manifest_path,
                )
            with patch("time.localtime", return_value=t2):
                finalize_signed_release(
                    "1.5.2",
                    unsigned_dir,
                    signature_path,
                    signed_dir_2,
                    trust_json_path=trust_path,
                    artifact_manifest_path=artifact_manifest_path,
                )

            for zip_name in (
                "pai-payload-1.5.2-win-x64.zip",
                "pai-desktop-1.5.2-win-x64.zip",
            ):
                z1 = signed_dir_1 / zip_name
                z2 = signed_dir_2 / zip_name
                self.assertEqual(pkg_mod.sha256_file(z1), pkg_mod.sha256_file(z2))
                self.assertEqual(z1.read_bytes(), z2.read_bytes())

                with zipfile.ZipFile(z1, "r") as zf:
                    sig_info = zf.getinfo("manifest.sig")
                    self.assertEqual(sig_info.date_time, FIXED_ZIP_DATETIME)
                    self.assertEqual(sig_info.create_system, 3)
                    self.assertEqual(sig_info.compress_type, zipfile.ZIP_DEFLATED)
                    self.assertEqual(sig_info.external_attr, 0o644 << 16)

            self.assertEqual(
                (signed_dir_1 / "manifest.json").read_bytes(),
                (signed_dir_2 / "manifest.json").read_bytes(),
            )
            self.assertEqual(
                (signed_dir_1 / "SHA256SUMS.txt").read_bytes(),
                (signed_dir_2 / "SHA256SUMS.txt").read_bytes(),
            )
            self.assertEqual(
                ver_mod.verify_release_archives(
                    "1.5.2",
                    signed_dir_1,
                    artifact_manifest_path,
                    require_signed=True,
                    trust_json_path=trust_path,
                ),
                [],
            )


class TestReleaseModuleInvocationSmoke(unittest.TestCase):
    """Clean-environment subprocess smoke tests for python -m release, signing, and packaging modules."""

    HELP_MODULES: tuple[str, ...] = (
        "tools.package_release",
        "tools.finalize_signed_release",
        "tools.sign_exact_manifest",
        "tools.sign_catalog",
        "packaging.build_installer",
        "packaging.build_portable_zip",
    )

    @staticmethod
    def _clean_env(**overrides: str) -> dict[str, str]:
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        env.update(overrides)
        return env

    def test_help_smoke_with_clean_pythonpath(self) -> None:
        env = self._clean_env()
        for module in self.HELP_MODULES:
            with self.subTest(module=module):
                proc = subprocess.run(
                    [sys.executable, "-m", module, "--help"],
                    cwd=REPO_ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"python -m {module} --help failed (rc={proc.returncode}): "
                    f"stdout={proc.stdout!r} stderr={proc.stderr!r}",
                )
                self.assertNotIn("ModuleNotFoundError", proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertIn("usage:", proc.stdout.lower())

    def test_update_installed_desktop_pai_smoke_with_clean_pythonpath(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            isolated_localappdata = Path(td)
            env = self._clean_env(LOCALAPPDATA=str(isolated_localappdata))
            proc = subprocess.run(
                [sys.executable, "-m", "tools.update_installed_desktop_pai"],
                cwd=REPO_ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            combined = f"{proc.stdout}\n{proc.stderr}"
            self.assertNotIn("ModuleNotFoundError", combined)
            self.assertNotIn("Traceback", combined)
            self.assertEqual(
                proc.returncode,
                1,
                f"Expected fail-closed exit 1 when target install dir is missing: "
                f"stdout={proc.stdout!r} stderr={proc.stderr!r}",
            )
            self.assertIn("Target directory not found", combined)
            self.assertEqual(
                list(isolated_localappdata.iterdir()),
                [],
                "Smoke run must not create or modify any local installation directory",
            )


if __name__ == "__main__":
    unittest.main()
