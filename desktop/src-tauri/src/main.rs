// Prevents additional console window on Windows in release
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
#![deny(unsafe_code)]

mod win32;

use std::io::{BufRead, BufReader, Read};
use std::net::TcpStream;
use std::path::{Path, PathBuf};
use std::process::{Child, Command};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::Duration;
use tauri::menu::{MenuBuilder, MenuItemBuilder};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{Emitter, Manager};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[derive(serde::Serialize, Clone)]
struct BridgeConfig {
    port: u16,
    token: String,
}

struct AppState {
    bridge_child: Mutex<Option<Child>>,
    close_to_tray: Mutex<bool>,
    bridge_port: Mutex<u16>,
    bridge_token: Mutex<String>,
    main_revealed: AtomicBool,
}

fn generate_token_with_rng<F, E>(fill_bytes: F) -> Result<String, String>
where
    F: FnOnce(&mut [u8]) -> Result<(), E>,
    E: std::fmt::Display,
{
    use std::fmt::Write;

    let mut buf = [0u8; 32];
    fill_bytes(&mut buf)
        .map_err(|err| format!("OS CSPRNG failed while generating bridge token: {err}"))?;

    let mut token = String::with_capacity(buf.len() * 2);
    for b in buf {
        let _ = write!(&mut token, "{:02x}", b);
    }
    Ok(token)
}

fn generate_token() -> Result<String, String> {
    generate_token_with_rng(getrandom::fill)
}

#[tauri::command]
fn get_bridge_config(state: tauri::State<AppState>) -> Result<BridgeConfig, String> {
    let port = *state.bridge_port.lock().map_err(|e| e.to_string())?;
    let token = state
        .bridge_token
        .lock()
        .map_err(|e| e.to_string())?
        .clone();
    Ok(BridgeConfig { port, token })
}

#[tauri::command]
fn set_close_behavior(to_tray: bool, state: tauri::State<AppState>) {
    if let Ok(mut lock) = state.close_to_tray.lock() {
        *lock = to_tray;
    }
}

#[tauri::command]
fn set_window_theme(window: tauri::WebviewWindow, dark: bool) {
    win32::apply_native_titlebar_theme(&window, dark);
}

#[tauri::command]
fn get_engine_status(state: tauri::State<AppState>) -> Result<serde_json::Value, String> {
    let mut ver = "1.5.4-beta.1".to_string();
    if let Ok(local_app) = std::env::var("LOCALAPPDATA") {
        for prog in ["HUGUR", "PAI"] {
            let v_file = Path::new(&local_app).join(format!("Programs/{}/VERSION", prog));
            if let Ok(v) = std::fs::read_to_string(v_file) {
                let trimmed = v.trim().to_string();
                if !trimmed.is_empty() {
                    ver = trimmed;
                    break;
                }
            }
        }
    }
    let port = *state.bridge_port.lock().map_err(|e| e.to_string())?;
    Ok(serde_json::json!({
        "status": "ready",
        "version": ver,
        "framework": "Tauri 2.0 (Rust)",
        "loopback": format!("127.0.0.1:{}", port)
    }))
}

#[tauri::command]
fn app_window_minimize(window: tauri::Window) {
    let _ = window.minimize();
}

#[tauri::command]
fn app_window_unminimize(window: tauri::Window) {
    let _ = window.show();
    let _ = window.unminimize();
    let _ = window.set_focus();
}

#[tauri::command]
fn app_window_toggle_maximize(window: tauri::Window) {
    if let Ok(is_max) = window.is_maximized() {
        if is_max {
            let _ = window.unmaximize();
        } else {
            let _ = window.maximize();
        }
    }
}

#[tauri::command]
fn app_window_close(window: tauri::Window, state: tauri::State<AppState>) {
    let to_tray = state.close_to_tray.lock().map(|l| *l).unwrap_or(true);
    if to_tray {
        let _ = window.hide();
    } else {
        if let Ok(mut lock) = state.bridge_child.lock() {
            if let Some(mut child) = lock.take() {
                let _ = child.kill();
            }
        }
        std::process::exit(0);
    }
}

#[tauri::command]
fn app_window_exit(state: tauri::State<AppState>) {
    if let Ok(mut lock) = state.bridge_child.lock() {
        if let Some(mut child) = lock.take() {
            let _ = child.kill();
        }
    }
    std::process::exit(0);
}

fn e2e_diag(msg: &str) {
    if std::env::var("HUGUR_E2E_DIAG").as_deref() == Ok("1") {
        eprintln!("[HUGUR-E2E] {}", msg);
    }
}

fn reveal_main_and_close_splash(app: &tauri::AppHandle) {
    e2e_diag("reveal_main_and_close_splash invoked");
    let state = app.state::<AppState>();
    state.main_revealed.store(true, Ordering::SeqCst);
    if let Some(main_win) = app.get_webview_window("main") {
        let _ = main_win.show();
        let _ = main_win.unminimize();
        let _ = main_win.set_focus();
    }
    if let Some(splash_win) = app.get_webview_window("splash") {
        let _ = splash_win.close();
    }
}

#[tauri::command]
fn set_startup_progress(app: tauri::AppHandle, stage: String, percent: u8) {
    let _ = app.emit(
        "hugur-startup-progress",
        serde_json::json!({
            "stage": stage,
            "percent": percent.min(100),
        }),
    );
}

#[tauri::command]
fn app_window_ready(app: tauri::AppHandle) {
    reveal_main_and_close_splash(&app);
}

#[cfg(debug_assertions)]
#[tauri::command]
fn get_e2e_mode() -> bool {
    std::env::var("HUGUR_E2E_REPORT_PATH")
        .map(|v| !v.trim().is_empty())
        .unwrap_or(false)
}

#[cfg(debug_assertions)]
#[tauri::command]
fn submit_e2e_report(
    app: tauri::AppHandle,
    state: tauri::State<AppState>,
    mut report: serde_json::Value,
) -> Result<(), String> {
    let report_path = std::env::var("HUGUR_E2E_REPORT_PATH")
        .ok()
        .map(|v| v.trim().to_string())
        .filter(|v| !v.is_empty())
        .ok_or_else(|| "E2E report mode is not enabled".to_string())?;

    let main_revealed = state.main_revealed.load(Ordering::SeqCst);
    let splash_closed = app.get_webview_window("splash").is_none();
    let main_present = app.get_webview_window("main").is_some();

    if let Some(obj) = report.as_object_mut() {
        obj.insert("mainRevealed".to_string(), serde_json::json!(main_revealed));
        obj.insert("splashClosed".to_string(), serde_json::json!(splash_closed));
        obj.insert("mainPresent".to_string(), serde_json::json!(main_present));
    }

    let serialized = serde_json::to_string_pretty(&report).map_err(|e| e.to_string())?;
    let tmp_path = format!("{}.tmp", report_path);
    std::fs::write(&tmp_path, serialized).map_err(|e| e.to_string())?;
    std::fs::rename(&tmp_path, &report_path).map_err(|e| e.to_string())?;
    e2e_diag(&format!("wrote E2E self-test report to {}", report_path));

    let exit_handle = app.clone();
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_millis(150));
        let st = exit_handle.state::<AppState>();
        if let Ok(mut lock) = st.bridge_child.lock() {
            if let Some(mut child) = lock.take() {
                let _ = child.kill();
            }
        }
        exit_handle.exit(0);
    });

    Ok(())
}

#[allow(dead_code)]
fn is_bridge_running_on_port(port: u16) -> bool {
    TcpStream::connect_timeout(
        &format!("127.0.0.1:{}", port).parse().unwrap(),
        Duration::from_millis(400),
    )
    .is_ok()
}

fn resolve_python_path() -> PathBuf {
    if let Ok(override_py) = std::env::var("HUGUR_PYTHON_BIN") {
        let trimmed = override_py.trim();
        if !trimmed.is_empty() {
            let candidate = PathBuf::from(trimmed);
            if candidate.is_file() {
                return candidate;
            }
        }
    }
    let local_app = std::env::var("LOCALAPPDATA").unwrap_or_default();
    for prog in ["HUGUR", "PAI"] {
        let pyw = Path::new(&local_app).join(format!("Programs/{}/python/pythonw.exe", prog));
        if pyw.is_file() {
            return pyw;
        }
        let py = Path::new(&local_app).join(format!("Programs/{}/python/python.exe", prog));
        if py.is_file() {
            return py;
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            let p1 = parent.join("python/pythonw.exe");
            if p1.is_file() {
                return p1;
            }
            let p2 = parent.join("../python/pythonw.exe");
            if p2.is_file() {
                return p2;
            }
        }
    }
    PathBuf::from(if cfg!(windows) {
        "pythonw.exe"
    } else {
        "python3"
    })
}

fn resolve_bridge_script() -> Option<PathBuf> {
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            let p0 = parent.join("bridge_server.py");
            if p0.is_file() {
                return Some(p0);
            }
            let p1 = parent.join("desktop/bridge_server.py");
            if p1.is_file() {
                return Some(p1);
            }
            let p2 = parent.join("../../../desktop/bridge_server.py");
            if p2.is_file() {
                return Some(p2);
            }
            let p3 = parent.join("../../../../desktop/bridge_server.py");
            if p3.is_file() {
                return Some(p3);
            }
            let p4 = parent.join("../../desktop/bridge_server.py");
            if p4.is_file() {
                return Some(p4);
            }
        }
    }
    let candidates = [
        "desktop/bridge_server.py",
        "../desktop/bridge_server.py",
        "../../desktop/bridge_server.py",
        "bridge_server.py",
    ];
    for c in &candidates {
        let p = Path::new(c);
        if p.is_file() {
            return Some(p.to_path_buf());
        }
    }
    let local_app = std::env::var("LOCALAPPDATA").unwrap_or_default();
    if !local_app.is_empty() {
        for prog in ["HUGUR", "PAI"] {
            let installed_root =
                Path::new(&local_app).join(format!("Programs/{}/bridge_server.py", prog));
            if installed_root.is_file() {
                return Some(installed_root);
            }
            let installed_p =
                Path::new(&local_app).join(format!("Programs/{}/desktop/bridge_server.py", prog));
            if installed_p.is_file() {
                return Some(installed_p);
            }
        }
    }
    None
}

fn spawn_bridge_daemon() -> (Option<Child>, u16, String) {
    let token = generate_token().unwrap_or_else(|err| {
        panic!("Fatal: cannot start HUGUR bridge without a cryptographically random token: {err}");
    });
    let py_bin = resolve_python_path();
    let script = match resolve_bridge_script() {
        Some(s) => s,
        None => {
            e2e_diag("resolve_bridge_script returned None");
            return (None, 8765, token);
        }
    };
    e2e_diag(&format!(
        "spawning bridge_server: py={} script={}",
        py_bin.display(),
        script.display()
    ));

    let mut cmd = Command::new(&py_bin);
    cmd.arg(&script);
    cmd.arg("--port");
    cmd.arg("0");
    cmd.env("PAI_BRIDGE_TOKEN", &token);
    cmd.env("PYTHONUNBUFFERED", "1");
    cmd.env("PYTHONIOENCODING", "utf-8");

    if let Some(script_dir) = script.parent() {
        cmd.current_dir(script_dir);
    }

    #[cfg(windows)]
    cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
    cmd.stdout(std::process::Stdio::piped());

    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(_) => return (None, 8765, token),
    };

    let mut actual_port = 8765u16;

    if let Some(stdout) = child.stdout.take() {
        let (tx, rx) = std::sync::mpsc::channel::<u16>();
        std::thread::spawn(move || {
            let mut reader = BufReader::new(stdout);
            let mut line = String::new();
            for _ in 0..30 {
                line.clear();
                match reader.read_line(&mut line) {
                    Ok(0) => break,
                    Ok(_) => {
                        if let Some(idx) = line.find("PAI_BRIDGE_READY") {
                            let rest = &line[idx + "PAI_BRIDGE_READY".len()..];
                            if let Ok(val) = serde_json::from_str::<serde_json::Value>(rest.trim())
                            {
                                if let Some(p) = val.get("port").and_then(|v| v.as_u64()) {
                                    let _ = tx.send(p as u16);
                                    break;
                                }
                            }
                        }
                    }
                    Err(_) => break,
                }
            }
            drop(tx);
            let mut buf = [0u8; 1024];
            let mut r = reader.into_inner();
            while let Ok(n) = r.read(&mut buf) {
                if n == 0 {
                    break;
                }
            }
        });

        match rx.recv_timeout(Duration::from_secs(10)) {
            Ok(p) => {
                actual_port = p;
                e2e_diag(&format!("bridge_server ready on port {}", actual_port));
            }
            Err(err) => {
                e2e_diag(&format!(
                    "bridge_server PAI_BRIDGE_READY wait ended ({}); falling back to port {}",
                    err, actual_port
                ));
            }
        }
    }

    (Some(child), actual_port, token)
}

fn main() {
    e2e_diag("main() starting");
    let (bridge_proc, port, token) = spawn_bridge_daemon();
    e2e_diag(&format!(
        "building tauri app (bridge_spawned={}, port={})",
        bridge_proc.is_some(),
        port
    ));

    let builder = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            let state = app.state::<AppState>();
            if !state.main_revealed.load(Ordering::SeqCst) {
                if let Some(splash) = app.get_webview_window("splash") {
                    let _ = splash.show();
                    let _ = splash.set_focus();
                    return;
                }
            }
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.show();
                let _ = window.unminimize();
                let _ = window.set_focus();
            }
        }))
        .manage(AppState {
            bridge_child: Mutex::new(bridge_proc),
            close_to_tray: Mutex::new(true),
            bridge_port: Mutex::new(port),
            bridge_token: Mutex::new(token),
            main_revealed: AtomicBool::new(false),
        });

    #[cfg(debug_assertions)]
    let builder = builder.invoke_handler(tauri::generate_handler![
        get_engine_status,
        get_bridge_config,
        set_window_theme,
        set_startup_progress,
        app_window_ready,
        app_window_minimize,
        app_window_unminimize,
        app_window_toggle_maximize,
        app_window_close,
        set_close_behavior,
        app_window_exit,
        get_e2e_mode,
        submit_e2e_report
    ]);

    #[cfg(not(debug_assertions))]
    let builder = builder.invoke_handler(tauri::generate_handler![
        get_engine_status,
        get_bridge_config,
        set_window_theme,
        set_startup_progress,
        app_window_ready,
        app_window_minimize,
        app_window_unminimize,
        app_window_toggle_maximize,
        app_window_close,
        set_close_behavior,
        app_window_exit
    ]);

    builder
        .setup(|app| {
            e2e_diag(&format!(
                "setup() entered (has_main={}, has_splash={})",
                app.get_webview_window("main").is_some(),
                app.get_webview_window("splash").is_some()
            ));
            if let Some(window) = app.get_webview_window("main") {
                win32::apply_native_titlebar_theme(&window, true);
            }
            // Fail-safe startup watchdog: reveal main window after 14s even if frontend resource gate stalls
            let watchdog_handle = app.handle().clone();
            std::thread::spawn(move || {
                std::thread::sleep(Duration::from_secs(14));
                let state = watchdog_handle.state::<AppState>();
                if !state.main_revealed.load(Ordering::SeqCst) {
                    reveal_main_and_close_splash(&watchdog_handle);
                }
            });
            let status_i =
                MenuItemBuilder::with_id("status", "HUGUR Studio v1.5.4-beta.1 (Active)")
                    .enabled(false)
                    .build(app)?;
            let show_i = MenuItemBuilder::with_id("show", "Open HUGUR Studio").build(app)?;
            let quit_i = MenuItemBuilder::with_id("quit", "Quit HUGUR Studio").build(app)?;

            let menu = MenuBuilder::new(app)
                .items(&[&status_i, &show_i, &quit_i])
                .build()?;

            let mut builder = TrayIconBuilder::new()
                .menu(&menu)
                .show_menu_on_left_click(false)
                .tooltip("HUGUR Studio - HUGUR AI (Running in Background)")
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "show" => {
                        if let Some(window) = app.get_webview_window("main") {
                            let _ = window.show();
                            let _ = window.unminimize();
                            let _ = window.set_focus();
                        }
                    }
                    "quit" => {
                        let state = app.state::<AppState>();
                        if let Ok(mut lock) = state.bridge_child.lock() {
                            if let Some(mut child) = lock.take() {
                                let _ = child.kill();
                            }
                        }
                        app.exit(0);
                    }
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        let app = tray.app_handle();
                        if let Some(window) = app.get_webview_window("main") {
                            let _ = window.show();
                            let _ = window.unminimize();
                            let _ = window.set_focus();
                        }
                    }
                });

            let tray_icon = app
                .default_window_icon()
                .cloned()
                .or_else(|| tauri::image::Image::from_app_icon_resource(32).ok())
                .unwrap_or_else(|| {
                    let mut rgba = Vec::with_capacity(16 * 16 * 4);
                    for _ in 0..(16 * 16) {
                        rgba.extend_from_slice(&[0x06, 0xb6, 0xd4, 0xff]);
                    }
                    tauri::image::Image::new_owned(rgba, 16, 16)
                });

            builder = builder.icon(tray_icon);

            if let Err(err) = builder.build(app) {
                eprintln!("[Tauri] Warning: Failed to build system tray icon: {err}");
            }

            e2e_diag("setup() completed");
            Ok(())
        })
        .on_window_event(|window, event| {
            match event {
                tauri::WindowEvent::CloseRequested { api, .. } => {
                    // Never treat splash window close/dismissal as closing main to tray or killing bridge
                    if window.label() == "splash" {
                        return;
                    }
                    let state = window.state::<AppState>();
                    let to_tray = {
                        let lock_res = state.close_to_tray.lock();
                        lock_res.map(|l| *l).unwrap_or(true)
                    };
                    if to_tray {
                        api.prevent_close();
                        let _ = window.hide();
                    } else {
                        let lock_res = state.bridge_child.lock();
                        if let Ok(mut lock) = lock_res {
                            if let Some(mut child) = lock.take() {
                                let _ = child.kill();
                            }
                        }
                    }
                }
                tauri::WindowEvent::Destroyed => {
                    if window.label() == "splash" {
                        return;
                    }
                    let state = window.state::<AppState>();
                    let lock_res = state.bridge_child.lock();
                    if let Ok(mut lock) = lock_res {
                        if let Some(mut child) = lock.take() {
                            let _ = child.kill();
                        }
                    }
                }
                _ => {}
            }
        })
        .run(tauri::generate_context!())
        .expect("error while running HUGUR Studio Tauri application");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_generate_token_format_and_uniqueness() {
        let tok1 = generate_token().expect("OS CSPRNG should produce a bridge token");
        let tok2 = generate_token().expect("OS CSPRNG should produce a second bridge token");

        assert_eq!(
            tok1.len(),
            64,
            "bridge token must be 64 hex characters (256 bits)"
        );
        assert_eq!(
            tok2.len(),
            64,
            "bridge token must be 64 hex characters (256 bits)"
        );
        assert!(
            tok1.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')),
            "bridge token must contain only lowercase hex characters"
        );
        assert!(
            tok2.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')),
            "bridge token must contain only lowercase hex characters"
        );
        assert!(
            !tok1.starts_with("pai_tok_"),
            "bridge token must never use the legacy predictable pai_tok_ prefix"
        );
        assert!(
            !tok2.starts_with("pai_tok_"),
            "bridge token must never use the legacy predictable pai_tok_ prefix"
        );
        assert_ne!(tok1, tok2, "consecutive bridge tokens must be distinct");
    }

    #[test]
    fn test_generate_token_fails_closed_on_rng_error() {
        let err = generate_token_with_rng(|_buf| Err::<(), _>("simulated CSPRNG failure"))
            .expect_err("generate_token must fail closed when the OS CSPRNG returns an error");

        assert!(
            err.contains("OS CSPRNG failed"),
            "error message should explain the CSPRNG failure: {err}"
        );
        assert!(
            err.contains("simulated CSPRNG failure"),
            "error message should preserve the underlying RNG error: {err}"
        );
    }

    #[test]
    fn test_generate_token_hex_encoding() {
        let tok = generate_token_with_rng(|buf| {
            for (i, byte) in buf.iter_mut().enumerate() {
                *byte = i as u8;
            }
            Ok::<(), std::convert::Infallible>(())
        })
        .expect("deterministic RNG fill should succeed");

        assert_eq!(
            tok,
            "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"
        );
    }

    #[test]
    fn test_bridge_config_serializes_expected_fields() {
        let cfg = BridgeConfig {
            port: 49152,
            token: "abc123".to_string(),
        };
        let json = serde_json::to_value(&cfg).expect("BridgeConfig should serialize");
        assert_eq!(json["port"], 49152);
        assert_eq!(json["token"], "abc123");
    }

    #[test]
    fn test_app_state_defaults_and_close_behavior_toggle() {
        let state = AppState {
            bridge_child: Mutex::new(None),
            close_to_tray: Mutex::new(true),
            bridge_port: Mutex::new(8765),
            bridge_token: Mutex::new("tok_test".to_string()),
            main_revealed: AtomicBool::new(false),
        };
        assert!(!state.main_revealed.load(Ordering::SeqCst));
        assert_eq!(*state.bridge_port.lock().unwrap(), 8765);
        assert_eq!(*state.bridge_token.lock().unwrap(), "tok_test");
        *state.close_to_tray.lock().unwrap() = false;
        assert!(!*state.close_to_tray.lock().unwrap());
    }

    #[test]
    fn test_resolve_bridge_script_finds_repo_script() {
        let found = resolve_bridge_script();
        assert!(
            found.is_some(),
            "Expected resolve_bridge_script() to locate desktop/bridge_server.py"
        );
    }
}
