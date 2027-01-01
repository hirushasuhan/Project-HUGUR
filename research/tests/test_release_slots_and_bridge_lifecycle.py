"""Tests for versioned release slots, atomic pointer switching, automatic rollback,
old-release pruning, cross-platform restart, and supervised bridge lifecycle.
"""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

try:
    import _bootstrap  # noqa: F401
except ImportError:
    from research.tests import _bootstrap  # noqa: F401

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

from desktop import apply_pending_update as apu  # noqa: E402
from desktop import bridge_server, desktop_launcher  # noqa: E402


def _make_release_zip(zip_path: Path, files: dict[str, str]) -> str:
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, content in files.items():
            zf.writestr(rel, content)
    return hashlib.sha256(zip_path.read_bytes()).hexdigest()


class TestVersionedReleaseSlots(unittest.TestCase):
    """Verify immutable releases/<version>/ staging, atomic current.json, rollback, and pruning."""

    def test_atomic_release_slot_activation_and_immutable_active_dir(self):
        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "HUGUR"
            pai_dir.mkdir(parents=True)

            # Activate v1.5.1
            z1 = Path(td) / "v1.5.1.zip"
            sha1 = _make_release_zip(
                z1,
                {
                    "bridge_server.py": 'PAI_CURRENT_VERSION = "1.5.1"\n',
                    "ui/index.html": "<html>v1.5.1</html>",
                },
            )
            (pai_dir / "pending_update.json").write_text(
                json.dumps(
                    {
                        "target_version": "1.5.1",
                        "staged_path": str(z1),
                        "expected_sha256": sha1,
                    }
                ),
                encoding="utf-8",
            )

            with patch.dict(
                os.environ,
                {
                    "HUGUR_INSTALL_DIR": str(pai_dir),
                    "PAI_ALLOW_UNSIGNED_DEV_UPDATE": "1",
                    "PAI_ENV": "test",
                },
            ):
                os.environ.pop("PAI_REQUIRE_SIGNED_UPDATE", None)
                self.assertTrue(apu.check_and_apply_pending())

            slot1 = pai_dir / "releases" / "1.5.1"
            self.assertTrue(slot1.is_dir())
            marker_before = (slot1 / "ui" / "index.html").read_text(encoding="utf-8")
            cur1 = json.loads(
                (pai_dir / "releases" / "current.json").read_text(encoding="utf-8")
            )
            self.assertEqual(cur1["version"], "1.5.1")
            self.assertIsNone(cur1["previous"])
            self.assertFalse((pai_dir / "pending_update.json").exists())

            # Upgrade to v1.5.2 — active slot 1.5.1 must remain completely untouched
            z2 = Path(td) / "v1.5.2.zip"
            sha2 = _make_release_zip(
                z2,
                {
                    "bridge_server.py": 'PAI_CURRENT_VERSION = "1.5.2"\n',
                    "ui/index.html": "<html>v1.5.2</html>",
                },
            )
            (pai_dir / "pending_update.json").write_text(
                json.dumps(
                    {
                        "target_version": "1.5.2",
                        "staged_path": str(z2),
                        "expected_sha256": sha2,
                    }
                ),
                encoding="utf-8",
            )

            with patch.dict(
                os.environ,
                {
                    "HUGUR_INSTALL_DIR": str(pai_dir),
                    "PAI_ALLOW_UNSIGNED_DEV_UPDATE": "1",
                    "PAI_ENV": "test",
                },
            ):
                os.environ.pop("PAI_REQUIRE_SIGNED_UPDATE", None)
                self.assertTrue(apu.check_and_apply_pending())

            self.assertEqual(
                (slot1 / "ui" / "index.html").read_text(encoding="utf-8"), marker_before
            )
            slot2 = pai_dir / "releases" / "1.5.2"
            self.assertEqual(
                (slot2 / "ui" / "index.html").read_text(encoding="utf-8"),
                "<html>v1.5.2</html>",
            )
            cur2 = json.loads(
                (pai_dir / "releases" / "current.json").read_text(encoding="utf-8")
            )
            self.assertEqual(cur2["version"], "1.5.2")
            self.assertEqual(cur2["previous"], "1.5.1")
            state = json.loads((pai_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["highest_seen"], "1.5.2")

    def test_mid_extraction_failure_cleans_staging_and_preserves_pending_and_current(
        self,
    ):
        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "HUGUR"
            slot1 = pai_dir / "releases" / "1.5.1"
            (slot1 / "ui").mkdir(parents=True)
            (slot1 / "ui" / "index.html").write_text(
                "<html>v1.5.1</html>", encoding="utf-8"
            )
            (pai_dir / "releases" / "current.json").write_text(
                json.dumps({"version": "1.5.1", "previous": None}),
                encoding="utf-8",
            )

            z2 = Path(td) / "v1.5.2.zip"
            sha2 = _make_release_zip(
                z2,
                {
                    "ui/index.html": "<html>v1.5.2</html>",
                    "bridge_server.py": "print('v1.5.2')\n",
                },
            )
            pending_payload = {
                "target_version": "1.5.2",
                "staged_path": str(z2),
                "expected_sha256": sha2,
            }
            (pai_dir / "pending_update.json").write_text(
                json.dumps(pending_payload), encoding="utf-8"
            )

            def _failing_extract(_zip_path: Path, staging_dir: Path) -> int:
                (staging_dir / "partial.txt").write_text("halfway", encoding="utf-8")
                raise OSError("Simulated disk I/O error mid-extraction")

            with (
                patch.dict(
                    os.environ,
                    {
                        "HUGUR_INSTALL_DIR": str(pai_dir),
                        "PAI_ALLOW_UNSIGNED_DEV_UPDATE": "1",
                        "PAI_ENV": "test",
                    },
                ),
                patch.object(
                    apu, "_extract_zip_to_staging", side_effect=_failing_extract
                ),
            ):
                os.environ.pop("PAI_REQUIRE_SIGNED_UPDATE", None)
                self.assertFalse(apu.check_and_apply_pending())

            # Partial staging folder deleted
            staging_leftovers = list((pai_dir / "releases").glob(".staging-*"))
            self.assertEqual(staging_leftovers, [])
            # Destination slot was never created
            self.assertFalse((pai_dir / "releases" / "1.5.2").exists())
            # releases/current.json remains unchanged
            cur = json.loads(
                (pai_dir / "releases" / "current.json").read_text(encoding="utf-8")
            )
            self.assertEqual(cur["version"], "1.5.1")
            # pending_update.json is preserved for retry
            self.assertTrue((pai_dir / "pending_update.json").is_file())

    def test_negative_control_invalid_target_version_path_traversal_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "HUGUR"
            pai_dir.mkdir(parents=True)
            z = Path(td) / "pkg.zip"
            sha = _make_release_zip(z, {"ui/index.html": "<html>x</html>"})
            (pai_dir / "pending_update.json").write_text(
                json.dumps(
                    {
                        "target_version": "../../evil",
                        "staged_path": str(z),
                        "expected_sha256": sha,
                    }
                ),
                encoding="utf-8",
            )

            with patch.dict(os.environ, {"HUGUR_INSTALL_DIR": str(pai_dir)}):
                self.assertFalse(apu.check_and_apply_pending())
            self.assertFalse((pai_dir / "releases" / "current.json").exists())

    def test_rollback_reverts_current_without_lowering_highest_seen_and_blocks_replay(
        self,
    ):
        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "HUGUR"
            for ver in ("1.5.1", "1.5.2"):
                d = pai_dir / "releases" / ver
                d.mkdir(parents=True)
                (d / "VERSION").write_text(ver, encoding="utf-8")
            (pai_dir / "releases" / "current.json").write_text(
                json.dumps({"version": "1.5.2", "previous": "1.5.1"}),
                encoding="utf-8",
            )
            (pai_dir / "state.json").write_text(
                json.dumps({"highest_seen": "1.5.2"}), encoding="utf-8"
            )

            restored = apu.rollback_release(pai_dir)
            self.assertEqual(restored, "1.5.1")

            cur = json.loads(
                (pai_dir / "releases" / "current.json").read_text(encoding="utf-8")
            )
            self.assertEqual(cur["version"], "1.5.1")
            self.assertIsNone(cur["previous"])
            # highest_seen MUST NOT be lowered
            state = json.loads((pai_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["highest_seen"], "1.5.2")

            # Negative control: replaying v1.5.1-beta.9 or v1.5.1 after rollback is blocked by highest_seen=1.5.2
            z_old = Path(td) / "v1.5.1.zip"
            sha_old = _make_release_zip(z_old, {"ui/index.html": "<html>replay</html>"})
            (pai_dir / "pending_update.json").write_text(
                json.dumps(
                    {
                        "target_version": "1.5.1",
                        "staged_path": str(z_old),
                        "expected_sha256": sha_old,
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"HUGUR_INSTALL_DIR": str(pai_dir)}):
                self.assertFalse(apu.check_and_apply_pending())

    def test_prune_old_releases_keeps_active_previous_and_staging(self):
        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "HUGUR"
            releases = pai_dir / "releases"
            for name in ("1.5.0", "1.5.1", "1.5.2", "1.5.3", ".staging-1.5.4-abc"):
                (releases / name).mkdir(parents=True)
            (releases / "current.json").write_text(
                json.dumps({"version": "1.5.3", "previous": "1.5.2"}),
                encoding="utf-8",
            )

            pruned = apu.prune_old_releases(pai_dir)
            self.assertEqual(sorted(pruned), ["1.5.0", "1.5.1"])
            self.assertFalse((releases / "1.5.0").exists())
            self.assertFalse((releases / "1.5.1").exists())
            self.assertTrue((releases / "1.5.2").is_dir())
            self.assertTrue((releases / "1.5.3").is_dir())
            self.assertTrue((releases / ".staging-1.5.4-abc").is_dir())

    def test_simulated_update_blocked_in_signed_mode_and_does_not_advance_highest_seen_in_dev(
        self,
    ):
        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "HUGUR"
            slot1 = pai_dir / "releases" / "1.5.1"
            slot1.mkdir(parents=True)
            (slot1 / "VERSION").write_text("1.5.1", encoding="utf-8")
            (pai_dir / "releases" / "current.json").write_text(
                json.dumps({"version": "1.5.1", "previous": None}),
                encoding="utf-8",
            )
            (pai_dir / "state.json").write_text(
                json.dumps({"highest_seen": "1.5.1"}), encoding="utf-8"
            )

            # 1. Production / signed mode rejects is_simulated, removes pending_update.json, leaves state untouched
            (pai_dir / "pending_update.json").write_text(
                json.dumps(
                    {
                        "target_version": "999.0.0",
                        "is_simulated": True,
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {
                    "HUGUR_INSTALL_DIR": str(pai_dir),
                    "PAI_REQUIRE_SIGNED_UPDATE": "1",
                    "PAI_ENV": "production",
                },
            ):
                self.assertFalse(apu.check_and_apply_pending())

            self.assertFalse((pai_dir / "pending_update.json").exists())
            self.assertFalse((pai_dir / "releases" / "999.0.0").exists())
            cur = json.loads(
                (pai_dir / "releases" / "current.json").read_text(encoding="utf-8")
            )
            self.assertEqual(cur["version"], "1.5.1")
            state = json.loads((pai_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["highest_seen"], "1.5.1")

            # 2. Dev override allows simulated update without advancing highest_seen
            (pai_dir / "pending_update.json").write_text(
                json.dumps(
                    {
                        "target_version": "9.9.9",
                        "is_simulated": True,
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {
                    "HUGUR_INSTALL_DIR": str(pai_dir),
                    "PAI_ALLOW_UNSIGNED_DEV_UPDATE": "1",
                    "PAI_ENV": "test",
                },
            ):
                os.environ.pop("PAI_REQUIRE_SIGNED_UPDATE", None)
                self.assertTrue(apu.check_and_apply_pending())

            cur_dev = json.loads(
                (pai_dir / "releases" / "current.json").read_text(encoding="utf-8")
            )
            self.assertEqual(cur_dev["version"], "9.9.9")
            state_dev = json.loads((pai_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state_dev["highest_seen"], "1.5.1")

    def test_active_slot_pending_update_unlinks_manifest_and_skips_reverification(
        self,
    ):
        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "HUGUR"
            slot = pai_dir / "releases" / "1.5.4"
            (slot / "ui").mkdir(parents=True)
            original_html = "<html>v1.5.4-active</html>"
            (slot / "ui" / "index.html").write_text(original_html, encoding="utf-8")
            (pai_dir / "releases" / "current.json").write_text(
                json.dumps({"version": "1.5.4", "previous": "1.5.3"}),
                encoding="utf-8",
            )
            (pai_dir / "state.json").write_text(
                json.dumps({"highest_seen": "1.5.4"}),
                encoding="utf-8",
            )

            z = Path(td) / "v1.5.4.zip"
            sha = _make_release_zip(
                z,
                {
                    "ui/index.html": "<html>v1.5.4-overwritten</html>",
                    "bridge_server.py": 'PAI_CURRENT_VERSION = "1.5.4"\n',
                },
            )
            pending_file = pai_dir / "pending_update.json"
            pending_payload = json.dumps(
                {
                    "target_version": "1.5.4",
                    "staged_path": str(z),
                    "expected_sha256": sha,
                }
            )
            pending_file.write_text(pending_payload, encoding="utf-8")

            env = {
                "HUGUR_INSTALL_DIR": str(pai_dir),
                "PAI_ALLOW_UNSIGNED_DEV_UPDATE": "1",
                "PAI_ENV": "test",
            }
            with (
                patch.dict(os.environ, env),
                patch.object(
                    apu, "_verify_archive_digest", wraps=apu._verify_archive_digest
                ) as mock_verify,
            ):
                os.environ.pop("PAI_REQUIRE_SIGNED_UPDATE", None)
                self.assertFalse(apu.check_and_apply_pending())
                self.assertEqual(mock_verify.call_count, 1)
                self.assertFalse(pending_file.exists())

                # Second call must return False immediately without re-running verification
                self.assertFalse(apu.check_and_apply_pending())
                self.assertEqual(mock_verify.call_count, 1)

            # Active slot files, current.json, and state.json remain unmodified
            self.assertEqual(
                (slot / "ui" / "index.html").read_text(encoding="utf-8"),
                original_html,
            )
            cur = json.loads(
                (pai_dir / "releases" / "current.json").read_text(encoding="utf-8")
            )
            self.assertEqual(cur, {"version": "1.5.4", "previous": "1.5.3"})
            state = json.loads((pai_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state, {"highest_seen": "1.5.4"})

            # Negative control: OSError while unlinking pending_update.json does not raise
            pending_file.write_text(pending_payload, encoding="utf-8")
            orig_unlink = Path.unlink

            def _failing_unlink(path_obj: Path, *args, **kwargs):
                if path_obj == pending_file:
                    raise OSError("locked manifest")
                return orig_unlink(path_obj, *args, **kwargs)

            with (
                patch.dict(os.environ, env),
                patch.object(Path, "unlink", _failing_unlink),
            ):
                os.environ.pop("PAI_REQUIRE_SIGNED_UPDATE", None)
                self.assertFalse(apu.check_and_apply_pending())

            self.assertEqual(
                (slot / "ui" / "index.html").read_text(encoding="utf-8"),
                original_html,
            )


class TestLauncherAndBridgeReleaseResolution(unittest.TestCase):
    """Verify desktop_launcher.py and bridge_server.py resolve from releases/current.json with flat fallback."""

    def test_launcher_and_bridge_resolve_release_slot_and_legacy_flat_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "HUGUR"
            (pai_dir / "ui").mkdir(parents=True)
            (pai_dir / "ui" / "index.html").write_text(
                "<html>legacy</html>", encoding="utf-8"
            )
            (pai_dir / "VERSION").write_text("1.5.0", encoding="utf-8")
            (pai_dir / "bridge_server.py").write_text(
                "# legacy bridge\n", encoding="utf-8"
            )

            # Legacy flat fallback when releases/current.json is absent
            with patch.dict(
                os.environ, {"HUGUR_INSTALL_DIR": str(pai_dir)}, clear=False
            ):
                os.environ.pop("PAI_ACTIVE_RELEASE_DIR", None)
                self.assertEqual(
                    desktop_launcher.resolve_bridge_script(pai_dir),
                    pai_dir / "bridge_server.py",
                )
                self.assertEqual(
                    desktop_launcher.resolve_ui_dir(pai_dir), pai_dir / "ui"
                )
                self.assertEqual(
                    desktop_launcher.resolve_active_version(pai_dir), "1.5.0"
                )

            # Activate versioned release slot
            slot = pai_dir / "releases" / "1.5.5"
            (slot / "ui").mkdir(parents=True)
            (slot / "ui" / "index.html").write_text(
                "<html>slot-1.5.5</html>", encoding="utf-8"
            )
            (slot / "bridge_server.py").write_text("# slot bridge\n", encoding="utf-8")
            (pai_dir / "releases" / "current.json").write_text(
                json.dumps({"version": "1.5.5", "previous": None}),
                encoding="utf-8",
            )

            with patch.dict(
                os.environ, {"HUGUR_INSTALL_DIR": str(pai_dir)}, clear=False
            ):
                os.environ.pop("PAI_ACTIVE_RELEASE_DIR", None)
                self.assertEqual(
                    desktop_launcher.resolve_bridge_script(pai_dir),
                    slot / "bridge_server.py",
                )
                self.assertEqual(desktop_launcher.resolve_ui_dir(pai_dir), slot / "ui")
                self.assertEqual(
                    desktop_launcher.resolve_active_version(pai_dir), "1.5.5"
                )
                self.assertEqual(bridge_server._resolve_ui_dir(), slot / "ui")
                self.assertEqual(bridge_server.get_pai_version(), "1.5.5")

    def test_symlinked_release_dir_rejected_by_bridge_and_launcher(self):
        """Negative control: symlinked releases/<version> directories are rejected by get_pai_version and resolve_active_version."""
        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "HUGUR"
            (pai_dir / "releases").mkdir(parents=True)
            (pai_dir / "VERSION").write_text("1.5.0", encoding="utf-8")

            outside_slot = Path(td) / "outside_slot"
            (outside_slot / "ui").mkdir(parents=True)
            (outside_slot / "ui" / "index.html").write_text(
                "<html>outside</html>", encoding="utf-8"
            )
            (outside_slot / "bridge_server.py").write_text(
                "# outside bridge\n", encoding="utf-8"
            )

            symlink_slot = pai_dir / "releases" / "1.5.5"
            try:
                symlink_slot.symlink_to(outside_slot, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("Symlinks not supported on this user/platform")

            (pai_dir / "releases" / "current.json").write_text(
                json.dumps({"version": "1.5.5", "previous": None}),
                encoding="utf-8",
            )

            with patch.dict(
                os.environ, {"HUGUR_INSTALL_DIR": str(pai_dir)}, clear=False
            ):
                os.environ.pop("PAI_ACTIVE_RELEASE_DIR", None)
                self.assertIsNone(apu.resolve_active_release_dir(pai_dir))
                self.assertIsNone(
                    bridge_server._resolve_active_release_dir_from_pointer()
                )
                self.assertEqual(
                    desktop_launcher.resolve_active_version(pai_dir), "1.5.0"
                )
                self.assertNotEqual(bridge_server.get_pai_version(), "1.5.5")

    def test_get_pai_install_dir_without_repo_fallback_returns_none(self):
        with tempfile.TemporaryDirectory() as td:
            empty_home = Path(td) / "home"
            empty_home.mkdir()
            env_overrides = {
                "HUGUR_INSTALL_DIR": "",
                "PAI_INSTALL_DIR": "",
                "LOCALAPPDATA": str(empty_home / "localappdata"),
                "XDG_DATA_HOME": str(empty_home / "xdg"),
                "HOME": str(empty_home),
            }
            with (
                patch.dict(os.environ, env_overrides, clear=False),
                patch.object(Path, "home", return_value=empty_home),
            ):
                self.assertIsNone(apu.get_pai_install_dir(fallback_to_repo_root=False))
                self.assertIsNone(bridge_server._resolve_install_root_for_releases())
                self.assertIsNotNone(
                    apu.get_pai_install_dir(fallback_to_repo_root=True)
                )

    def test_launcher_auto_rollbacks_broken_release_and_prunes_old_slots(self):
        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "HUGUR"
            releases = pai_dir / "releases"
            # Old release that should be pruned after boot
            (releases / "1.5.0").mkdir(parents=True)
            # Known good previous release
            good_slot = releases / "1.5.1"
            good_slot.mkdir(parents=True)
            (good_slot / "bridge_server.py").write_text(
                "from http.server import BaseHTTPRequestHandler\n"
                "HOST = '127.0.0.1'\n"
                "PAI_BRIDGE_TOKEN = 'good_tok_151'\n"
                "class PAIBridgeHandler(BaseHTTPRequestHandler):\n"
                "    def log_message(self, *a): pass\n",
                encoding="utf-8",
            )
            # Broken newly activated release (raises on import)
            bad_slot = releases / "1.5.2"
            bad_slot.mkdir(parents=True)
            (bad_slot / "bridge_server.py").write_text(
                "raise RuntimeError('Simulated broken release startup')\n",
                encoding="utf-8",
            )
            (releases / "current.json").write_text(
                json.dumps({"version": "1.5.2", "previous": "1.5.1"}),
                encoding="utf-8",
            )
            (pai_dir / "state.json").write_text(
                json.dumps({"highest_seen": "1.5.2"}), encoding="utf-8"
            )

            orig_sys_path = list(sys.path)
            with patch.dict(os.environ, {}, clear=False):
                ok, srv, port, tok = desktop_launcher.start_bridge_server(
                    pai_dir=pai_dir
                )
                try:
                    self.assertTrue(ok)
                    self.assertIsNotNone(srv)
                    self.assertGreater(port, 0)
                    self.assertEqual(tok, "good_tok_151")
                    # current.json reverted to 1.5.1
                    cur = json.loads(
                        (releases / "current.json").read_text(encoding="utf-8")
                    )
                    self.assertEqual(cur["version"], "1.5.1")
                    # highest_seen remained 1.5.2
                    state = json.loads(
                        (pai_dir / "state.json").read_text(encoding="utf-8")
                    )
                    self.assertEqual(state["highest_seen"], "1.5.2")
                    # Old unused slot 1.5.0 pruned
                    self.assertFalse((releases / "1.5.0").exists())
                finally:
                    if srv is not None:
                        srv.shutdown()
                        srv.server_close()
                    sys.path[:] = orig_sys_path


class TestCrossPlatformTeardownAndSupervisedLifecycle(unittest.TestCase):
    """Verify cross-platform teardown/relaunch, POSIX parent watchdog, and Tauri main.rs structure."""

    def test_relaunch_command_resolution_across_platforms(self):
        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "HUGUR"
            pai_dir.mkdir(parents=True)

            # Explicit launch_exe takes precedence
            custom_bin = pai_dir / "custom-hugur"
            custom_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            self.assertEqual(
                apu._resolve_relaunch_command(
                    pai_dir, launch_exe=str(custom_bin), platform_name="linux"
                ),
                [str(custom_bin)],
            )

            # macOS .app bundle
            app_bundle = pai_dir / "HUGUR Studio.app"
            app_bundle.mkdir()
            self.assertEqual(
                apu._resolve_relaunch_command(
                    pai_dir, launch_exe=str(app_bundle), platform_name="darwin"
                ),
                ["open", "-n", str(app_bundle)],
            )
            self.assertEqual(
                apu._resolve_relaunch_command(pai_dir, platform_name="darwin"),
                ["open", "-n", str(app_bundle)],
            )

            # Windows executable
            win_exe = pai_dir / "hugur-desktop.exe"
            win_exe.write_bytes(b"MZ")
            self.assertEqual(
                apu._resolve_relaunch_command(pai_dir, platform_name="win32"),
                [str(win_exe)],
            )

            # Linux native binary
            linux_bin = pai_dir / "hugur-desktop"
            linux_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            self.assertEqual(
                apu._resolve_relaunch_command(pai_dir, platform_name="linux"),
                [str(linux_bin)],
            )

    def test_resolve_relaunch_command_negative_controls_invalid_and_missing_targets(
        self,
    ):
        """Negative controls: missing, empty, or directory launch targets are ignored and empty installs return None."""
        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "HUGUR"
            pai_dir.mkdir(parents=True)

            missing_exe = pai_dir / "does-not-exist"
            plain_dir = pai_dir / "not-a-binary"
            plain_dir.mkdir()
            app_dir = pai_dir / "Fake.app"
            app_dir.mkdir()

            orig_is_dir = Path.is_dir

            def _is_dir_no_system_app(path_obj: Path) -> bool:
                if path_obj == Path("/Applications/HUGUR Studio.app"):
                    return False
                return orig_is_dir(path_obj)

            with patch.object(Path, "is_dir", _is_dir_no_system_app):
                for plat in ("linux", "win32", "darwin"):
                    # Empty install with no launch_exe returns None
                    self.assertIsNone(
                        apu._resolve_relaunch_command(pai_dir, platform_name=plat)
                    )
                    # Missing file target returns None when no fallback exists
                    self.assertIsNone(
                        apu._resolve_relaunch_command(
                            pai_dir, launch_exe=str(missing_exe), platform_name=plat
                        )
                    )
                    # Non-.app directory target is rejected on all platforms
                    self.assertIsNone(
                        apu._resolve_relaunch_command(
                            pai_dir, launch_exe=str(plain_dir), platform_name=plat
                        )
                    )
                    # Empty string launch_exe is ignored
                    self.assertIsNone(
                        apu._resolve_relaunch_command(
                            pai_dir, launch_exe="", platform_name=plat
                        )
                    )

                # .app directory target is rejected on non-macOS platforms
                for non_mac in ("linux", "win32"):
                    self.assertIsNone(
                        apu._resolve_relaunch_command(
                            pai_dir, launch_exe=str(app_dir), platform_name=non_mac
                        )
                    )

                # Invalid/missing launch_exe falls back to active release-slot desktop_launcher.py over legacy root
                legacy_launcher = pai_dir / "desktop" / "desktop_launcher.py"
                legacy_launcher.parent.mkdir(parents=True)
                legacy_launcher.write_text("# legacy\n", encoding="utf-8")

                slot_dir = pai_dir / "releases" / "1.6.1"
                slot_launcher = slot_dir / "desktop" / "desktop_launcher.py"
                slot_launcher.parent.mkdir(parents=True)
                slot_launcher.write_text("# active slot\n", encoding="utf-8")
                (pai_dir / "releases" / "current.json").write_text(
                    json.dumps({"version": "1.6.1", "previous": None}),
                    encoding="utf-8",
                )

                cmd_from_missing = apu._resolve_relaunch_command(
                    pai_dir, launch_exe=str(missing_exe), platform_name="linux"
                )
                self.assertEqual(cmd_from_missing, [sys.executable, str(slot_launcher)])

                cmd_from_dir = apu._resolve_relaunch_command(
                    pai_dir, launch_exe=str(plain_dir), platform_name="win32"
                )
                self.assertEqual(cmd_from_dir, [sys.executable, str(slot_launcher)])

    def test_apply_and_restart_negative_controls_missing_target_and_malformed_pending(
        self,
    ):
        """Negative controls: apply_and_restart skips Popen when no valid launch target exists and tolerates malformed metadata."""
        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "HUGUR"
            pai_dir.mkdir(parents=True)
            invalid_dir_target = pai_dir / "not-an-exe"
            invalid_dir_target.mkdir()

            # 1. Missing/directory launch_exe with no fallback binary or launcher -> no Popen
            for bad_target in (
                str(pai_dir / "missing-hugur-bin"),
                str(invalid_dir_target),
                "   ",
            ):
                for apply_result in (True, False):
                    (pai_dir / "pending_update.json").write_text(
                        json.dumps(
                            {
                                "app_pid": "not-an-int",
                                "bridge_pid": -5,
                                "launch_exe": bad_target,
                            }
                        ),
                        encoding="utf-8",
                    )
                    with (
                        patch.dict(os.environ, {"HUGUR_INSTALL_DIR": str(pai_dir)}),
                        patch.object(apu.sys, "platform", "linux"),
                        patch.object(
                            apu, "check_and_apply_pending", return_value=apply_result
                        ),
                        patch.object(apu, "_terminate_pid") as mock_term,
                        patch.object(apu.subprocess, "Popen") as mock_popen,
                    ):
                        applied = apu.apply_and_restart(grace_seconds=0)

                    self.assertEqual(applied, apply_result)
                    self.assertFalse(mock_popen.called)
                    # Non-int app_pid coerced to None before _terminate_pid
                    self.assertEqual(mock_term.call_args_list[0].args, (None,))
                    self.assertEqual(mock_term.call_args_list[1].args, (-5,))

            # 2. Malformed pending_update.json does not crash and skips Popen when no target exists
            (pai_dir / "pending_update.json").write_text(
                "{corrupt json", encoding="utf-8"
            )
            with (
                patch.dict(os.environ, {"HUGUR_INSTALL_DIR": str(pai_dir)}),
                patch.object(apu.sys, "platform", "linux"),
                patch.object(apu, "check_and_apply_pending", return_value=False),
                patch.object(apu.subprocess, "Popen") as mock_popen,
            ):
                self.assertFalse(apu.apply_and_restart(grace_seconds=0))
            self.assertFalse(mock_popen.called)

    def test_terminate_pid_negative_controls_and_posix_sigkill_fallback(self):
        """Negative controls: _terminate_pid ignores self/init/invalid PIDs and escalates stuck POSIX PIDs to SIGKILL."""
        # 1. Self, init, non-positive, boolean, and non-int PIDs are never signaled
        invalid_pids = [None, 0, 1, -10, os.getpid(), True, False, "9999"]
        with (
            patch.object(apu.sys, "platform", "linux"),
            patch.object(apu.os, "kill") as mock_kill,
        ):
            for bad_pid in invalid_pids:
                apu._terminate_pid(bad_pid)  # type: ignore[arg-type]
        self.assertFalse(mock_kill.called)

        with (
            patch.object(apu.sys, "platform", "win32"),
            patch.object(apu.subprocess, "run") as mock_run,
        ):
            for bad_pid in invalid_pids:
                apu._terminate_pid(bad_pid)  # type: ignore[arg-type]
        self.assertFalse(mock_run.called)

        # 2. POSIX clean exit sends SIGTERM only (no SIGKILL)
        kill_calls = []
        with (
            patch.object(apu.sys, "platform", "linux"),
            patch.object(
                apu.os, "kill", side_effect=lambda p, s: kill_calls.append((p, s))
            ),
            patch.object(apu, "_is_pid_running", return_value=False),
            patch.object(apu.time, "sleep"),
        ):
            apu._terminate_pid(4242, timeout=0.5)
        self.assertEqual(kill_calls, [(4242, signal.SIGTERM)])

        # 3. POSIX stuck process escalates from SIGTERM to SIGKILL after deadline
        stuck_calls = []
        monotonic_vals = iter([0.0, 0.2, 5.0])
        sigkill = getattr(signal, "SIGKILL", 9)
        with (
            patch.object(apu.sys, "platform", "linux"),
            patch.object(apu.signal, "SIGKILL", sigkill, create=True),
            patch.object(
                apu.os, "kill", side_effect=lambda p, s: stuck_calls.append((p, s))
            ),
            patch.object(apu, "_is_pid_running", return_value=True),
            patch.object(
                apu.time, "monotonic", side_effect=lambda: next(monotonic_vals, 10.0)
            ),
            patch.object(apu.time, "sleep"),
        ):
            apu._terminate_pid(5252, timeout=0.5)
        self.assertEqual(stuck_calls, [(5252, signal.SIGTERM), (5252, sigkill)])

        # 4. Windows taskkill OSError and POSIX PermissionError fail safely without raising
        with (
            patch.object(apu.sys, "platform", "win32"),
            patch.object(apu.subprocess, "run", side_effect=OSError("access denied")),
        ):
            apu._terminate_pid(6262)

        with (
            patch.object(apu.sys, "platform", "linux"),
            patch.object(apu.os, "kill", side_effect=PermissionError("not permitted")),
        ):
            apu._terminate_pid(6262)

    @unittest.skipIf(os.name == "nt", "POSIX live process teardown test")
    def test_apply_and_restart_stops_recorded_pids_and_relaunches_on_posix(self):
        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "HUGUR"
            pai_dir.mkdir(parents=True)
            fake_exe = pai_dir / "hugur-desktop"
            fake_exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")

            # Spawn two dummy processes simulating app_pid and ephemeral-port bridge_pid
            dummy_app = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(30)"]
            )
            dummy_bridge = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(30)"]
            )
            try:
                z = Path(td) / "v1.6.0.zip"
                sha = _make_release_zip(z, {"ui/index.html": "<html>1.6.0</html>"})
                (pai_dir / "pending_update.json").write_text(
                    json.dumps(
                        {
                            "target_version": "1.6.0",
                            "staged_path": str(z),
                            "expected_sha256": sha,
                            "app_pid": dummy_app.pid,
                            "bridge_pid": dummy_bridge.pid,
                            "launch_exe": str(fake_exe),
                        }
                    ),
                    encoding="utf-8",
                )

                with (
                    patch.dict(
                        os.environ,
                        {
                            "HUGUR_INSTALL_DIR": str(pai_dir),
                            "PAI_ALLOW_UNSIGNED_DEV_UPDATE": "1",
                            "PAI_ENV": "test",
                        },
                    ),
                    patch.object(apu.subprocess, "Popen") as mock_popen,
                ):
                    os.environ.pop("PAI_REQUIRE_SIGNED_UPDATE", None)
                    applied = apu.apply_and_restart(grace_seconds=0)

                self.assertTrue(applied)
                self.assertIsNotNone(dummy_app.wait(timeout=3.0))
                self.assertIsNotNone(dummy_bridge.wait(timeout=3.0))
                self.assertTrue(mock_popen.called)
                launched_cmd = mock_popen.call_args[0][0]
                self.assertEqual(launched_cmd, [str(fake_exe)])
            finally:
                for p in (dummy_app, dummy_bridge):
                    if p.poll() is None:
                        p.kill()
                        p.wait(timeout=2.0)

    @unittest.skipIf(os.name == "nt", "POSIX parent-PID watchdog test")
    def test_posix_parent_watchdog_exits_bridge_within_two_seconds_on_sigkill(self):
        # Spawn a dummy parent process and pass its PID to bridge_server.py --port 0 --parent-pid <pid>
        dummy_parent = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"]
        )
        env = os.environ.copy()
        env["PAI_BRIDGE_TOKEN"] = "test_watchdog_token"
        env["PAI_WATCH_PARENT"] = "1"
        env["PYTHONPATH"] = (
            f"{REPO_ROOT}{os.pathsep}{env['PYTHONPATH']}"
            if env.get("PYTHONPATH")
            else str(REPO_ROOT)
        )
        bridge_script = REPO_ROOT / "desktop" / "bridge_server.py"
        bridge_proc = subprocess.Popen(
            [
                sys.executable,
                str(bridge_script),
                "--port",
                "0",
                "--parent-pid",
                str(dummy_parent.pid),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            ready_port = None
            assert bridge_proc.stdout is not None
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                line = bridge_proc.stdout.readline()
                if not line:
                    break
                if "PAI_BRIDGE_READY" in line:
                    payload = line.split("PAI_BRIDGE_READY", 1)[1].strip()
                    ready_port = json.loads(payload)["port"]
                    break
            self.assertIsNotNone(ready_port, "Bridge did not emit PAI_BRIDGE_READY")
            self.assertGreater(ready_port, 0)

            # Forcefully terminate the simulated host PID with SIGKILL
            t0 = time.monotonic()
            os.kill(dummy_parent.pid, signal.SIGKILL)
            dummy_parent.wait(timeout=2.0)

            # Bridge watchdog must exit within 2 seconds
            rc = bridge_proc.wait(timeout=2.0)
            elapsed = time.monotonic() - t0
            self.assertEqual(rc, 0)
            self.assertLessEqual(elapsed, 2.0)
        finally:
            if dummy_parent.poll() is None:
                dummy_parent.kill()
                dummy_parent.wait(timeout=2.0)
            if bridge_proc.poll() is None:
                bridge_proc.kill()
                bridge_proc.wait(timeout=2.0)

    def test_tauri_main_rs_spawns_bridge_after_single_instance_and_configures_job_object(
        self,
    ):
        tauri_src_dir = REPO_ROOT / "desktop" / "src-tauri" / "src"
        all_rs = "\n".join(
            p.read_text(encoding="utf-8") for p in sorted(tauri_src_dir.rglob("*.rs"))
        )
        main_rs = (tauri_src_dir / "main.rs").read_text(encoding="utf-8")
        # Extract fn main() body
        main_idx = main_rs.index("fn main()")
        main_body = main_rs[main_idx:]
        single_inst_idx = main_body.index("tauri_plugin_single_instance::init")
        setup_idx = main_body.index(".setup(|app|")
        spawn_idx = main_body.index("spawn_bridge_daemon()")

        # spawn_bridge_daemon() MUST appear inside .setup(), strictly AFTER single-instance init
        self.assertGreater(setup_idx, single_inst_idx)
        self.assertGreater(spawn_idx, setup_idx)
        self.assertNotIn("spawn_bridge_daemon()", main_body[:single_inst_idx])

        # Windows Job Object with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE and JOB_OBJECT_LIMIT_BREAKAWAY_OK
        # must be configured in the isolated platform_win32 module and invoked from the bridge module
        platform_win32_rs = (
            REPO_ROOT / "desktop" / "src-tauri" / "src" / "platform_win32.rs"
        ).read_text(encoding="utf-8")
        self.assertIn("mod platform_win32;", main_rs)
        self.assertIn("attach_child_to_kill_on_close_job(&child)", all_rs)
        self.assertIn("JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE", platform_win32_rs)
        self.assertIn("JOB_OBJECT_LIMIT_BREAKAWAY_OK", platform_win32_rs)
        self.assertIn(
            "JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK",
            platform_win32_rs,
        )
        self.assertIn("AssignProcessToJobObject", platform_win32_rs)
        self.assertIn("mod release_slots;", main_rs)

    def test_signed_release_slot_immutability_and_prerelease_upgrade(self):
        """A signed release activated by check_and_apply_pending remains immutable and passes Updater.verify_release re-verification."""
        from research import ed25519_ref
        from research.updater import MANIFEST, SIGNATURE, Updater, build_manifest

        seed = bytes(range(32))
        pub = ed25519_ref.secret_to_public(seed)
        const_sha = hashlib.sha256(b"test constitution").hexdigest()

        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "HUGUR"
            trust_dir = pai_dir / "research"
            trust_dir.mkdir(parents=True)
            (trust_dir / "trust.json").write_text(
                json.dumps(
                    {
                        "keys": [
                            {"id": "rel-1", "public_hex": pub.hex(), "revoked": False}
                        ],
                        "constitution_sha256": const_sha,
                    }
                ),
                encoding="utf-8",
            )
            (pai_dir / "state.json").write_text(
                json.dumps({"highest_seen": "1.5.4-beta.1"}),
                encoding="utf-8",
            )

            # Build a signed pai-desktop release zip for 1.5.4-beta.2
            src_dir = Path(td) / "rel_src"
            (src_dir / "ui").mkdir(parents=True)
            (src_dir / "ui" / "index.html").write_text(
                "<html>1.5.4-beta.2</html>", encoding="utf-8"
            )
            (src_dir / "bridge_server.py").write_text(
                'PAI_CURRENT_VERSION = "1.5.4-beta.2"\n', encoding="utf-8"
            )
            manifest_bytes = build_manifest(
                str(src_dir), "pai-desktop", "1.5.4-beta.2", const_sha
            )
            sig_bytes = ed25519_ref.sign(seed, manifest_bytes)
            (src_dir / MANIFEST).write_bytes(manifest_bytes)
            (src_dir / SIGNATURE).write_bytes(sig_bytes)

            rel_zip = Path(td) / "hugur-1.5.4-beta.2.zip"
            with zipfile.ZipFile(rel_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                for p in sorted(src_dir.rglob("*")):
                    if p.is_file():
                        zf.write(p, p.relative_to(src_dir).as_posix())

            (pai_dir / "pending_update.json").write_text(
                json.dumps(
                    {
                        "target_version": "1.5.4-beta.2",
                        "staged_path": str(rel_zip),
                    }
                ),
                encoding="utf-8",
            )

            with patch.dict(
                os.environ,
                {"HUGUR_INSTALL_DIR": str(pai_dir), "PAI_REQUIRE_SIGNED_UPDATE": "1"},
            ):
                self.assertTrue(apu.check_and_apply_pending())

            slot_dir = pai_dir / "releases" / "1.5.4-beta.2"
            self.assertTrue(slot_dir.is_dir())
            # Signed slot must NOT have unlisted VERSION file stamped into it
            self.assertFalse((slot_dir / "VERSION").exists())
            cur = json.loads(
                (pai_dir / "releases" / "current.json").read_text(encoding="utf-8")
            )
            self.assertEqual(cur["version"], "1.5.4-beta.2")
            state = json.loads((pai_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["highest_seen"], "1.5.4-beta.2")

            # Subsequent Updater.verify_release(slot_dir, check_rollback=False) must pass with zero tampering or unlisted files
            verifier = Updater(str(trust_dir), str(pai_dir), product="pai-desktop")
            reverified = verifier.verify_release(str(slot_dir), check_rollback=False)
            self.assertEqual(reverified.version, "1.5.4-beta.2")

    def test_signed_release_target_version_spoofing_rejected(self):
        """Negative control: signed 1.2.0 release with spoofed target_version='9.9.9' is rejected with no state change."""
        from research import ed25519_ref
        from research.updater import MANIFEST, SIGNATURE, build_manifest

        seed = bytes(range(32))
        pub = ed25519_ref.secret_to_public(seed)
        const_sha = hashlib.sha256(b"test constitution").hexdigest()

        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "HUGUR"
            trust_dir = pai_dir / "research"
            trust_dir.mkdir(parents=True)
            (trust_dir / "trust.json").write_text(
                json.dumps(
                    {
                        "keys": [
                            {"id": "rel-1", "public_hex": pub.hex(), "revoked": False}
                        ],
                        "constitution_sha256": const_sha,
                    }
                ),
                encoding="utf-8",
            )
            (pai_dir / "releases" / "1.1.0").mkdir(parents=True)
            (pai_dir / "releases" / "current.json").write_text(
                json.dumps({"version": "1.1.0", "previous": None}),
                encoding="utf-8",
            )
            (pai_dir / "state.json").write_text(
                json.dumps({"highest_seen": "1.1.0"}),
                encoding="utf-8",
            )

            src_dir = Path(td) / "rel_120"
            (src_dir / "ui").mkdir(parents=True)
            (src_dir / "ui" / "index.html").write_text(
                "<html>1.2.0</html>", encoding="utf-8"
            )
            manifest_bytes = build_manifest(
                str(src_dir), "pai-desktop", "1.2.0", const_sha
            )
            sig_bytes = ed25519_ref.sign(seed, manifest_bytes)
            (src_dir / MANIFEST).write_bytes(manifest_bytes)
            (src_dir / SIGNATURE).write_bytes(sig_bytes)

            rel_zip = Path(td) / "hugur-1.2.0.zip"
            with zipfile.ZipFile(rel_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                for p in sorted(src_dir.rglob("*")):
                    if p.is_file():
                        zf.write(p, p.relative_to(src_dir).as_posix())

            (pai_dir / "pending_update.json").write_text(
                json.dumps(
                    {
                        "target_version": "9.9.9",
                        "staged_path": str(rel_zip),
                    }
                ),
                encoding="utf-8",
            )

            with patch.dict(
                os.environ,
                {"HUGUR_INSTALL_DIR": str(pai_dir), "PAI_REQUIRE_SIGNED_UPDATE": "1"},
            ):
                self.assertFalse(apu.check_and_apply_pending())

            self.assertFalse((pai_dir / "releases" / "9.9.9").exists())
            self.assertFalse((pai_dir / "releases" / "1.2.0").exists())
            cur = json.loads(
                (pai_dir / "releases" / "current.json").read_text(encoding="utf-8")
            )
            self.assertEqual(cur["version"], "1.1.0")
            state = json.loads((pai_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["highest_seen"], "1.1.0")

    def test_windows_fallback_taskkill_and_relaunch_breakaway_flags(self):
        """Mocked Windows apply_and_restart with app_pid=None runs hidden taskkill for desktop exes and relaunches GUI with breakaway flags only."""
        expected_breakaway_flags = 0x01000000 | 0x00000200
        create_no_window = 0x08000000

        class _FakeStartupInfo:
            def __init__(self):
                self.dwFlags = 0
                self.wShowWindow = None

        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "HUGUR"
            pai_dir.mkdir(parents=True)
            win_exe = pai_dir / "hugur-desktop.exe"
            win_exe.write_bytes(b"MZ")
            (pai_dir / "pending_update.json").write_text(
                json.dumps(
                    {"app_pid": None, "bridge_pid": None, "launch_exe": str(win_exe)}
                ),
                encoding="utf-8",
            )

            with (
                patch.dict(os.environ, {"HUGUR_INSTALL_DIR": str(pai_dir)}),
                patch.object(apu.sys, "platform", "win32"),
                patch.object(apu.time, "sleep"),
                patch.object(apu, "check_and_apply_pending", return_value=True),
                patch.object(
                    apu.subprocess, "STARTUPINFO", _FakeStartupInfo, create=True
                ),
                patch.object(apu.subprocess, "run") as mock_run,
                patch.object(apu.subprocess, "Popen") as mock_popen,
            ):
                applied = apu.apply_and_restart(grace_seconds=0)

            self.assertTrue(applied)
            taskkill_cmds = [call.args[0] for call in mock_run.call_args_list]
            self.assertIn(["taskkill", "/F", "/IM", "hugur-desktop.exe"], taskkill_cmds)
            self.assertIn(["taskkill", "/F", "/IM", "pai-desktop.exe"], taskkill_cmds)
            for call in mock_run.call_args_list:
                run_flags = call.kwargs.get("creationflags", 0)
                self.assertTrue(run_flags & create_no_window)
                si = call.kwargs.get("startupinfo")
                self.assertIsNotNone(si)
                self.assertTrue(si.dwFlags & 1)
                self.assertEqual(si.wShowWindow, 0)

            self.assertTrue(mock_popen.called)
            relaunch_flags = mock_popen.call_args.kwargs.get("creationflags", 0)
            self.assertEqual(relaunch_flags, expected_breakaway_flags)
            self.assertEqual(relaunch_flags & create_no_window, 0)
            self.assertIsNone(mock_popen.call_args.kwargs.get("startupinfo"))

            # Exception during Windows fallback cleanup must be logged via _log_update instead of silently ignored
            with (
                patch.dict(os.environ, {"HUGUR_INSTALL_DIR": str(pai_dir)}),
                patch.object(apu.sys, "platform", "win32"),
                patch.object(apu.time, "sleep"),
                patch.object(apu, "check_and_apply_pending", return_value=True),
                patch.object(apu, "_log_update") as mock_log,
                patch.object(
                    apu.subprocess, "run", side_effect=OSError("taskkill failed")
                ),
                patch.object(apu.subprocess, "Popen"),
            ):
                apu.apply_and_restart(grace_seconds=0)
            self.assertTrue(
                any(
                    "Windows fallback process cleanup failed" in str(c.args[0])
                    for c in mock_log.call_args_list
                )
            )

    def test_bridge_apply_update_spawns_applicator_with_breakaway_flags_on_windows(
        self,
    ):
        """bridge_server.py spawns apply_pending_update.py --restart with CREATE_BREAKAWAY_FROM_JOB | CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP on Windows."""
        expected_flags = 0x01000000 | 0x08000000 | 0x00000200
        with tempfile.TemporaryDirectory() as td:
            pai_dir = Path(td) / "HUGUR"
            pai_dir.mkdir(parents=True)
            staged_zip = pai_dir / "staged.zip"
            staged_zip.write_bytes(b"PK")

            mgr = bridge_server.PAIUpdateManager()
            mgr.download_state.update(
                {
                    "status": "ready",
                    "target_version": "1.6.0",
                    "staged_path": str(staged_zip),
                    "manifest_path": None,
                    "signature_path": None,
                    "expected_sha256": None,
                    "is_simulated": False,
                    "verification_mode": "signed",
                }
            )

            with (
                patch.dict(os.environ, {"HUGUR_INSTALL_DIR": str(pai_dir)}),
                patch.object(bridge_server.sys, "platform", "win32"),
                patch.object(bridge_server.subprocess, "Popen") as mock_popen,
            ):
                res = mgr.apply_update()

            self.assertTrue(res.get("success"), f"apply_update failed: {res}")
            self.assertTrue(mock_popen.called)
            spawn_cmd = mock_popen.call_args.args[0]
            self.assertIn("--restart", spawn_cmd)
            self.assertEqual(
                mock_popen.call_args.kwargs.get("creationflags"), expected_flags
            )


if __name__ == "__main__":
    unittest.main()
