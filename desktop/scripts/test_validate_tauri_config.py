#!/usr/bin/env python3
"""Unit tests (including negative controls) for validate_tauri_config.py and validate_tauri_ipc.py."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from desktop.scripts.validate_tauri_config import validate_desktop_config
from desktop.scripts.validate_tauri_ipc import (
    DEFAULT_UI_DIR,
    _default_js_paths,
    validate_tauri_ipc,
)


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
                "build": {"beforeBuildCommand": "", "frontendDist": "../ui"},
                "app": {
                    "withGlobalTauri": True,
                    "windows": [
                        {"label": "main", "title": "HUGUR Studio"},
                        {"label": "splash", "title": "Starting", "url": "splash.html"},
                    ],
                    "security": {
                        "csp": (
                            "default-src 'self' http://127.0.0.1:*; "
                            "script-src 'self'; "
                            "style-src 'self' 'unsafe-inline'; "
                            "connect-src 'self' http://127.0.0.1:*;"
                        ),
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
                "main-capability": {
                    "identifier": "main-capability",
                    "windows": ["main"],
                    "permissions": [
                        "core:event:allow-listen",
                        "core:window:allow-start-dragging",
                    ],
                },
                "splash-capability": {
                    "identifier": "splash-capability",
                    "windows": ["splash"],
                    "permissions": [
                        "core:event:allow-listen",
                        "core:window:allow-start-dragging",
                    ],
                },
            }
        ),
        encoding="utf-8",
    )
    return tauri_conf, caps_path, cargo_toml


def _make_valid_ipc_fixture(root: Path) -> tuple[Path, Path, Path]:
    main_rs = root / "main.rs"
    main_rs.write_text(
        """
const EVENT_WINDOW_HIDDEN: &str = "hugur://window-hidden";
const EVENT_WINDOW_SHOWN: &str = "hugur://window-shown";

fn emit_hidden(window: &tauri::Window) {
    let _ = window.emit(EVENT_WINDOW_HIDDEN, serde_json::json!({"visible": false, "source": "close"}));
}

fn emit_shown(window: &tauri::Window) {
    let _ = window.emit(EVENT_WINDOW_SHOWN, serde_json::json!({"visible": true, "source": "tray"}));
}

#[tauri::command]
fn set_close_behavior(to_tray: bool, state: tauri::State<AppState>) {}

#[tauri::command]
fn set_startup_progress(app: tauri::AppHandle, stage: String, percent: u8) {
    let _ = app.emit(
        "hugur-startup-progress",
        serde_json::json!({"stage": stage, "percent": percent}),
    );
}

#[tauri::command]
fn app_window_ready(app: tauri::AppHandle) {}

fn main() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![
            set_close_behavior,
            set_startup_progress,
            app_window_ready
        ]);
}
""",
        encoding="utf-8",
    )

    app_js = root / "app.js"
    app_js.write_text(
        """
function invokeTauri(cmd, args = {}) { return Promise.resolve(null); }
const listenFn = window.__TAURI__?.event?.listen;
listenFn("hugur://window-hidden", () => {});
listenFn("hugur://window-shown", () => {});
invokeTauri("set_close_behavior", { toTray: true });
invokeTauri("set_startup_progress", { stage: "ready", percent: 100 });
invokeTauri("app_window_ready");
""",
        encoding="utf-8",
    )

    splash_js = root / "splash.js"
    splash_js.write_text(
        """
window.__TAURI__?.event?.listen?.("hugur-startup-progress", (ev) => {
  const payload = (ev && ev.payload) || {};
  console.log(payload.stage, payload.percent);
});
""",
        encoding="utf-8",
    )
    return main_rs, app_js, splash_js


class TestValidateTauriConfig(unittest.TestCase):
    def test_repo_config_passes_validation_with_zero_warnings(self) -> None:
        errors, warnings = validate_desktop_config()
        self.assertEqual(errors, [], f"Unexpected repo config errors: {errors}")
        self.assertEqual(warnings, [], f"Unexpected repo config warnings: {warnings}")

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
            data["app"]["security"]["csp"] = (
                "default-src *; script-src 'self'; connect-src 'self';"
            )
            conf.write_text(json.dumps(data), encoding="utf-8")

            errors, _ = validate_desktop_config(conf, caps, cargo)
            self.assertTrue(any("wildcard" in e for e in errors), errors)

    def test_negative_control_script_src_unsafe_eval_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conf, caps, cargo = _make_valid_fixture(Path(td))
            data = json.loads(conf.read_text(encoding="utf-8"))
            data["app"]["security"]["csp"] = (
                "default-src 'self'; script-src 'self' 'unsafe-eval'; "
                "style-src 'self' 'unsafe-inline'; connect-src 'self';"
            )
            conf.write_text(json.dumps(data), encoding="utf-8")

            errors, _ = validate_desktop_config(conf, caps, cargo)
            self.assertTrue(
                any("'script-src'" in e and "'unsafe-eval'" in e for e in errors),
                errors,
            )

    def test_negative_control_script_src_unsafe_inline_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conf, caps, cargo = _make_valid_fixture(Path(td))
            data = json.loads(conf.read_text(encoding="utf-8"))
            data["app"]["security"]["csp"] = (
                "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline'; connect-src 'self';"
            )
            conf.write_text(json.dumps(data), encoding="utf-8")

            errors, _ = validate_desktop_config(conf, caps, cargo)
            self.assertTrue(
                any("'script-src'" in e and "'unsafe-inline'" in e for e in errors),
                errors,
            )

    def test_negative_control_default_src_unsafe_directives_fail(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conf, caps, cargo = _make_valid_fixture(Path(td))
            data = json.loads(conf.read_text(encoding="utf-8"))
            data["app"]["security"]["csp"] = (
                "default-src 'self' 'unsafe-eval' 'unsafe-inline'; "
                "script-src 'self'; connect-src 'self';"
            )
            conf.write_text(json.dumps(data), encoding="utf-8")

            errors, _ = validate_desktop_config(conf, caps, cargo)
            self.assertTrue(
                any("'default-src'" in e and "'unsafe-eval'" in e for e in errors),
                errors,
            )
            self.assertTrue(
                any("'default-src'" in e and "'unsafe-inline'" in e for e in errors),
                errors,
            )

    def test_negative_control_script_src_wildcard_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conf, caps, cargo = _make_valid_fixture(Path(td))
            data = json.loads(conf.read_text(encoding="utf-8"))
            data["app"]["security"]["csp"] = (
                "default-src 'self'; script-src 'self' http://127.0.0.1:*; "
                "connect-src 'self';"
            )
            conf.write_text(json.dumps(data), encoding="utf-8")

            errors, _ = validate_desktop_config(conf, caps, cargo)
            self.assertTrue(
                any("'script-src'" in e and "wildcard" in e for e in errors), errors
            )

    def test_negative_control_missing_icon_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conf, caps, cargo = _make_valid_fixture(Path(td))
            data = json.loads(conf.read_text(encoding="utf-8"))
            data["bundle"]["icon"].append("icons/nonexistent.ico")
            conf.write_text(json.dumps(data), encoding="utf-8")

            errors, _ = validate_desktop_config(conf, caps, cargo)
            self.assertTrue(any("Missing bundle icon" in e for e in errors), errors)

    def test_negative_control_empty_capabilities_json_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conf, caps, cargo = _make_valid_fixture(Path(td))
            caps.write_text("{}", encoding="utf-8")

            errors, _ = validate_desktop_config(conf, caps, cargo)
            self.assertTrue(any("must not be empty" in e for e in errors), errors)

    def test_negative_control_missing_window_capability_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conf, caps, cargo = _make_valid_fixture(Path(td))
            caps.write_text(
                json.dumps(
                    {
                        "main-capability": {
                            "identifier": "main-capability",
                            "windows": ["main"],
                            "permissions": ["core:event:allow-listen"],
                        }
                    }
                ),
                encoding="utf-8",
            )

            errors, _ = validate_desktop_config(conf, caps, cargo)
            self.assertTrue(
                any(
                    "missing explicit capability coverage for window 'splash'" in e
                    for e in errors
                ),
                errors,
            )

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


class TestValidateTauriIpc(unittest.TestCase):
    def test_repo_ipc_contract_passes(self) -> None:
        errors, stats = validate_tauri_ipc()
        self.assertEqual(errors, [], f"Unexpected repo IPC errors: {errors}")
        self.assertGreaterEqual(stats["rust_commands"], 11)
        self.assertGreaterEqual(stats["rust_events"], 3)

    def test_valid_ipc_fixture_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            main_rs, app_js, splash_js = _make_valid_ipc_fixture(Path(td))
            errors, _ = validate_tauri_ipc(
                main_rs_path=main_rs,
                js_paths=(app_js, splash_js),
                allowed_unused_commands={},
            )
            self.assertEqual(errors, [])

    def test_negative_control_unknown_ipc_command_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            main_rs, app_js, splash_js = _make_valid_ipc_fixture(Path(td))
            app_js.write_text(
                app_js.read_text(encoding="utf-8")
                + '\ninvokeTauri("nonexistent_cmd");\n',
                encoding="utf-8",
            )
            errors, _ = validate_tauri_ipc(
                main_rs_path=main_rs,
                js_paths=(app_js, splash_js),
                allowed_unused_commands={},
            )
            self.assertTrue(
                any("unknown Tauri command 'nonexistent_cmd'" in e for e in errors),
                errors,
            )

    def test_negative_control_mismatched_argument_key_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            main_rs, app_js, splash_js = _make_valid_ipc_fixture(Path(td))
            app_js.write_text(
                app_js.read_text(encoding="utf-8").replace(
                    "{ toTray: true }", "{ to_tray: true }"
                ),
                encoding="utf-8",
            )
            errors, _ = validate_tauri_ipc(
                main_rs_path=main_rs,
                js_paths=(app_js, splash_js),
                allowed_unused_commands={},
            )
            self.assertTrue(
                any("unknown argument key(s) to_tray" in e for e in errors), errors
            )
            self.assertTrue(
                any("missing required argument key(s): toTray" in e for e in errors),
                errors,
            )

    def test_negative_control_missing_required_argument_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            main_rs, app_js, splash_js = _make_valid_ipc_fixture(Path(td))
            app_js.write_text(
                app_js.read_text(encoding="utf-8").replace(
                    '{ stage: "ready", percent: 100 }', '{ stage: "ready" }'
                ),
                encoding="utf-8",
            )
            errors, _ = validate_tauri_ipc(
                main_rs_path=main_rs,
                js_paths=(app_js, splash_js),
                allowed_unused_commands={},
            )
            self.assertTrue(
                any("missing required argument key(s): percent" in e for e in errors),
                errors,
            )

    def test_negative_control_unverified_event_name_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            main_rs, app_js, splash_js = _make_valid_ipc_fixture(Path(td))
            app_js.write_text(
                app_js.read_text(encoding="utf-8")
                + '\nlistenFn("hugur://ghost-event", () => {});\n',
                encoding="utf-8",
            )
            errors, _ = validate_tauri_ipc(
                main_rs_path=main_rs,
                js_paths=(app_js, splash_js),
                allowed_unused_commands={},
            )
            self.assertTrue(
                any(
                    "unverified Tauri event 'hugur://ghost-event'" in e for e in errors
                ),
                errors,
            )

    def test_negative_control_missing_event_listener_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            main_rs, app_js, splash_js = _make_valid_ipc_fixture(Path(td))
            splash_js.write_text("// listener removed\n", encoding="utf-8")
            errors, _ = validate_tauri_ipc(
                main_rs_path=main_rs,
                js_paths=(app_js, splash_js),
                allowed_unused_commands={},
            )
            self.assertTrue(
                any(
                    "Rust emits Tauri event 'hugur-startup-progress' with no matching listener"
                    in e
                    for e in errors
                ),
                errors,
            )

    def test_negative_control_mismatched_event_payload_key_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            main_rs, app_js, splash_js = _make_valid_ipc_fixture(Path(td))
            splash_js.write_text(
                splash_js.read_text(encoding="utf-8").replace(
                    "payload.percent", "payload.progressPct"
                ),
                encoding="utf-8",
            )
            errors, _ = validate_tauri_ipc(
                main_rs_path=main_rs,
                js_paths=(app_js, splash_js),
                allowed_unused_commands={},
            )
            self.assertTrue(
                any("unknown payload key(s) progressPct" in e for e in errors), errors
            )

    def test_default_js_paths_scans_all_non_vendor_ui_scripts_and_excludes_vendor(
        self,
    ) -> None:
        discovered = _default_js_paths()
        rel_paths = {p.relative_to(DEFAULT_UI_DIR).as_posix() for p in discovered}
        all_ui_js = {
            p.relative_to(DEFAULT_UI_DIR).as_posix()
            for p in DEFAULT_UI_DIR.rglob("*.js")
        }
        vendor_js = {
            p
            for p in all_ui_js
            if p.startswith("assets/vendor/") or p.startswith("assets/openui/")
        }
        self.assertEqual(
            rel_paths,
            all_ui_js - vendor_js,
            "validate_tauri_ipc must scan every non-vendor JS file under desktop/ui/",
        )
        self.assertIn("app.js", rel_paths)
        self.assertIn("splash.js", rel_paths)
        self.assertIn("assets/artifact_preview_host.js", rel_paths)
        self.assertIn("a11y_live.js", rel_paths)
        self.assertIn("openui_host.js", rel_paths)
        self.assertGreaterEqual(len(vendor_js), 4)
        for vendored in vendor_js:
            self.assertNotIn(vendored, rel_paths)

    def test_negative_control_broken_ipc_in_assets_and_top_level_script_fails(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            main_rs, app_js, splash_js = _make_valid_ipc_fixture(root)
            assets_dir = root / "assets"
            vendor_dir = assets_dir / "vendor"
            openui_dir = assets_dir / "openui"
            vendor_dir.mkdir(parents=True)
            openui_dir.mkdir(parents=True)

            # Vendored bundles with bogus invokeTauri calls must be ignored.
            (vendor_dir / "hljs.min.js").write_text(
                'invokeTauri("vendor_ignored_cmd");\n', encoding="utf-8"
            )
            (openui_dir / "openui-bundle.min.js").write_text(
                'invokeTauri("openui_ignored_cmd");\n', encoding="utf-8"
            )

            # Clean asset + top-level scripts pass.
            preview_host = assets_dir / "artifact_preview_host.js"
            preview_host.write_text("// clean helper\n", encoding="utf-8")
            top_helper = root / "top_level_helper.js"
            top_helper.write_text("// clean top-level helper\n", encoding="utf-8")

            errors_clean, _ = validate_tauri_ipc(
                main_rs_path=main_rs,
                js_paths=_default_js_paths(app_js, splash_js),
                allowed_unused_commands={},
            )
            self.assertEqual(errors_clean, [])

            # Broken call inside assets/artifact_preview_host.js fails with relative path.
            preview_host.write_text('invokeTauri("unknown_cmd");\n', encoding="utf-8")
            errors_asset, _ = validate_tauri_ipc(
                main_rs_path=main_rs,
                js_paths=_default_js_paths(app_js, splash_js),
                allowed_unused_commands={},
            )
            self.assertTrue(
                any(
                    "assets/artifact_preview_host.js:1 invokes unknown Tauri command 'unknown_cmd'"
                    in e
                    for e in errors_asset
                ),
                errors_asset,
            )

            # Broken call inside a top-level UI script fails with relative path.
            preview_host.write_text("// clean helper\n", encoding="utf-8")
            top_helper.write_text('invokeTauri("unknown_top_cmd");\n', encoding="utf-8")
            errors_top, _ = validate_tauri_ipc(
                main_rs_path=main_rs,
                js_paths=_default_js_paths(app_js, splash_js),
                allowed_unused_commands={},
            )
            self.assertTrue(
                any(
                    "top_level_helper.js:1 invokes unknown Tauri command 'unknown_top_cmd'"
                    in e
                    for e in errors_top
                ),
                errors_top,
            )


if __name__ == "__main__":
    unittest.main()
