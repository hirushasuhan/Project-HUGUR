#!/usr/bin/env python3
"""Unit tests (including negative controls) for validate_tauri_config.py."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from validate_tauri_config import validate_desktop_config  # noqa: E402


def _make_valid_fixture(root: Path) -> tuple[Path, Path, Path]:
    ui_dir = root / "ui"
    ui_dir.mkdir(parents=True)
    (ui_dir / "splash.html").write_text("<html></html>", encoding="utf-8")

    src_tauri = root / "src-tauri"
    icons_dir = src_tauri / "icons"
    schemas_dir = src_tauri / "gen" / "schemas"
    icons_dir.mkdir(parents=True)
    schemas_dir.mkdir(parents=True)
    (icons_dir / "icon.png").write_bytes(b"PNG")

    cargo_toml = src_tauri / "Cargo.toml"
    cargo_toml.write_text(
        '[package]\nname = "hugur-desktop"\nversion = "1.5.4-beta.1"\n',
        encoding="utf-8",
    )

    tauri_conf = src_tauri / "tauri.conf.json"
    tauri_conf.write_text(
        json.dumps(
            {
                "productName": "HUGUR Studio",
                "version": "1.5.4-beta.1",
                "identifier": "com.hugur.studio",
                "build": {"frontendDist": "../ui"},
                "app": {
                    "withGlobalTauri": False,
                    "windows": [
                        {"label": "main", "title": "HUGUR Studio"},
                        {"label": "splash", "title": "Starting", "url": "splash.html"},
                    ],
                    "security": {
                        "csp": "default-src 'self'; connect-src 'self' http://127.0.0.1:*;",
                    },
                },
                "bundle": {"icon": ["icons/icon.png"]},
            }
        ),
        encoding="utf-8",
    )

    caps_path = schemas_dir / "capabilities.json"
    caps_path.write_text(
        json.dumps(
            {
                "default": {
                    "identifier": "default",
                    "windows": ["main"],
                    "permissions": ["core:default"],
                }
            }
        ),
        encoding="utf-8",
    )
    return tauri_conf, caps_path, cargo_toml


class TestValidateTauriConfig(unittest.TestCase):
    def test_repo_config_passes_validation(self) -> None:
        errors, _warnings = validate_desktop_config()
        self.assertEqual(errors, [], f"Unexpected repo config errors: {errors}")

    def test_valid_fixture_has_zero_errors_and_zero_warnings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conf, caps, cargo = _make_valid_fixture(Path(td))
            errors, warnings = validate_desktop_config(conf, caps, cargo)
            self.assertEqual(errors, [])
            self.assertEqual(warnings, [])

    def test_negative_control_version_mismatch_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conf, caps, cargo = _make_valid_fixture(Path(td))
            data = json.loads(conf.read_text(encoding="utf-8"))
            data["version"] = "9.9.9"
            conf.write_text(json.dumps(data), encoding="utf-8")

            errors, _ = validate_desktop_config(conf, caps, cargo)
            self.assertTrue(any("Version mismatch" in e for e in errors), errors)

    def test_negative_control_wildcard_csp_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conf, caps, cargo = _make_valid_fixture(Path(td))
            data = json.loads(conf.read_text(encoding="utf-8"))
            data["app"]["security"]["csp"] = "default-src *; connect-src 'self';"
            conf.write_text(json.dumps(data), encoding="utf-8")

            errors, _ = validate_desktop_config(conf, caps, cargo)
            self.assertTrue(any("wildcard" in e for e in errors), errors)

    def test_negative_control_missing_icon_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conf, caps, cargo = _make_valid_fixture(Path(td))
            data = json.loads(conf.read_text(encoding="utf-8"))
            data["bundle"]["icon"].append("icons/nonexistent.ico")
            conf.write_text(json.dumps(data), encoding="utf-8")

            errors, _ = validate_desktop_config(conf, caps, cargo)
            self.assertTrue(any("Missing bundle icon" in e for e in errors), errors)

    def test_negative_control_malformed_capabilities_entry_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conf, caps, cargo = _make_valid_fixture(Path(td))
            caps.write_text(
                json.dumps({"broken": {"identifier": "broken"}}), encoding="utf-8"
            )

            errors, _ = validate_desktop_config(conf, caps, cargo)
            self.assertTrue(any("missing required key" in e for e in errors), errors)

    def test_negative_control_invalid_json_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conf, caps, cargo = _make_valid_fixture(Path(td))
            caps.write_text("{invalid json", encoding="utf-8")

            errors, _ = validate_desktop_config(conf, caps, cargo)
            self.assertTrue(any("Invalid JSON" in e for e in errors), errors)


if __name__ == "__main__":
    unittest.main()
