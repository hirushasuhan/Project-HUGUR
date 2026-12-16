// Prevents additional console window on Windows in release
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
#![deny(unsafe_code)]

mod win32;

mod release_slots;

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

const DEFAULT_BRIDGE_PORT: u16 = 8765;
const DEFAULT_APP_VERSION: &str = "1.5.4-beta.1";
const BRIDGE_READY_MARKER: &str = "PAI_BRIDGE_READY";
const BRIDGE_STDOUT_MAX_LINES: usize = 30;

#[derive(serde::Serialize, Clone, Debug, PartialEq, Eq)]
struct BridgeConfig {
    port: u16,
    token: String,
}

struct AppState {
    bridge_child: Mutex<Option<Child>>,
    bridge_job: Mutex<Option<win32::BridgeJobObject>>,
    close_to_tray: Mutex<bool>,
    bridge_port: Mutex<u16>,
    bridge_token: Mutex<String>,
    main_revealed: AtomicBool,
}

impl AppState {
    #[cfg(test)]
    fn new(bridge_child: Option<Child>, port: u16, token: String) -> Self {
        Self {
            bridge_child: Mutex::new(bridge_child),
            bridge_job: Mutex::new(None),
            close_to_tray: Mutex::new(true),
            bridge_port: Mutex::new(port),
            bridge_token: Mutex::new(token),
            main_revealed: AtomicBool::new(false),
        }
    }

    fn bridge_config(&self) -> Result<BridgeConfig, String> {
        let port = *self.bridge_port.lock().map_err(|e| e.to_string())?;
        let token = self.bridge_token.lock().map_err(|e| e.to_string())?.clone();
        Ok(BridgeConfig { port, token })
    }

    fn set_close_to_tray(&self, to_tray: bool) {
        if let Ok(mut lock) = self.close_to_tray.lock() {
            *lock = to_tray;
        }
    }

    fn should_close_to_tray(&self) -> bool {
        self.close_to_tray.lock().map(|l| *l).unwrap_or(true)
    }

    fn mark_main_revealed(&self) {
        self.main_revealed.store(true, Ordering::SeqCst);
    }

    fn is_main_revealed(&self) -> bool {
        self.main_revealed.load(Ordering::SeqCst)
    }

    fn engine_status_payload(&self, version: String) -> Result<serde_json::Value, String> {
        let port = *self.bridge_port.lock().map_err(|e| e.to_string())?;
        Ok(serde_json::json!({
            "status": "ready",
            "version": version,
            "framework": "Tauri 2.0 (Rust)",
            "loopback": format!("127.0.0.1:{}", port)
        }))
    }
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

fn generate_token_or_panic() -> String {
    generate_token().unwrap_or_else(|err| {
        panic!("Fatal: cannot start HUGUR bridge without a cryptographically random token: {err}");
    })
}

fn resolve_install_dir() -> Option<PathBuf> {
    for env_key in ["HUGUR_INSTALL_DIR", "PAI_INSTALL_DIR"] {
        if let Ok(val) = std::env::var(env_key) {
            let trimmed = val.trim();
            if !trimmed.is_empty() {
                return Some(PathBuf::from(trimmed));
            }
        }
    }
    if let Ok(local_app) = std::env::var("LOCALAPPDATA") {
        if !local_app.trim().is_empty() {
            for prog in ["HUGUR", "PAI"] {
                let cand = Path::new(&local_app).join(format!("Programs/{}", prog));
                if cand.is_dir() {
                    return Some(cand);
                }
            }
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            if parent.join("releases").join("current.json").is_file() {
                return Some(parent.to_path_buf());
            }
            if let Some(grand) = parent.parent() {
                if grand.join("releases").join("current.json").is_file() {
                    return Some(grand.to_path_buf());
                }
            }
        }
    }
    #[cfg(target_os = "macos")]
    {
        if let Ok(home) = std::env::var("HOME") {
            let base = Path::new(&home).join("Library/Application Support");
            for prog in ["HUGUR", "PAI"] {
                let cand = base.join(prog);
                if cand.is_dir() {
                    return Some(cand);
                }
            }
        }
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        let xdg_base = std::env::var("XDG_DATA_HOME")
            .ok()
            .filter(|s| !s.trim().is_empty())
            .map(PathBuf::from)
            .or_else(|| {
                std::env::var("HOME")
                    .ok()
                    .map(|h| Path::new(&h).join(".local/share"))
            });
        if let Some(base) = xdg_base {
            for prog in ["HUGUR", "PAI"] {
                let cand = base.join(prog);
                if cand.is_dir() {
                    return Some(cand);
                }
            }
        }
    }
    None
}

fn resolve_version_from_base_dir(local_app: Option<&Path>) -> String {
    if let Some(base) = local_app {
        for prog in ["HUGUR", "PAI"] {
            let root = base.join(format!("Programs/{}", prog));
            if let Some(v) = release_slots::resolve_version_from_root(&root) {
                return v;
            }
        }
    }
    DEFAULT_APP_VERSION.to_string()
}

fn resolve_active_version() -> String {
    if let Some(install_dir) = resolve_install_dir() {
        if let Some(v) = release_slots::resolve_version_from_root(&install_dir) {
            return v;
        }
    }
    let local_app = std::env::var("LOCALAPPDATA").ok().map(PathBuf::from);
    resolve_version_from_base_dir(local_app.as_deref())
}

fn build_startup_progress_payload(stage: String, percent: u8) -> serde_json::Value {
    serde_json::json!({
        "stage": stage,
        "percent": percent.min(100),
    })
}

fn parse_bridge_ready_port(line: &str) -> Option<u16> {
    let idx = line.find(BRIDGE_READY_MARKER)?;
    let rest = &line[idx + BRIDGE_READY_MARKER.len()..];
    let val = serde_json::from_str::<serde_json::Value>(rest.trim()).ok()?;
    let port_u64 = val.get("port")?.as_u64()?;
    if port_u64 == 0 {
        return None;
    }
    u16::try_from(port_u64).ok()
}

fn try_read_bridge_port_from_reader<R: BufRead>(reader: &mut R) -> Option<u16> {
    let mut line = String::new();
    for _ in 0..BRIDGE_STDOUT_MAX_LINES {
        line.clear();
        match reader.read_line(&mut line) {
            Ok(0) => break,
            Ok(_) => {
                if let Some(port) = parse_bridge_ready_port(&line) {
                    return Some(port);
                }
            }
            Err(_) => break,
        }
    }
    None
}

#[tauri::command]
fn get_bridge_config(state: tauri::State<AppState>) -> Result<BridgeConfig, String> {
    state.bridge_config()
}

#[tauri::command]
fn set_close_behavior(to_tray: bool, state: tauri::State<AppState>) {
    state.set_close_to_tray(to_tray);
}

#[tauri::command]
fn set_window_theme(window: tauri::WebviewWindow, dark: bool) {
    win32::apply_native_titlebar_theme(&window, dark);
}

#[tauri::command]
fn get_engine_status(state: tauri::State<AppState>) -> Result<serde_json::Value, String> {
    let ver = resolve_active_version();
    state.engine_status_payload(ver)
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
    if state.should_close_to_tray() {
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

fn reveal_main_and_close_splash(app: &tauri::AppHandle) {
    let state = app.state::<AppState>();
    state.mark_main_revealed();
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
        build_startup_progress_payload(stage, percent),
    );
}

#[tauri::command]
fn app_window_ready(app: tauri::AppHandle) {
    reveal_main_and_close_splash(&app);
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

fn resolve_bridge_script() -> Option<(PathBuf, Option<PathBuf>)> {
    // 1. Prefer active immutable release slot listed in releases/current.json
    if let Some(install_dir) = resolve_install_dir() {
        if let Some((script, from_slot)) =
            release_slots::resolve_bridge_script_from_root(&install_dir)
        {
            if from_slot {
                let slot_dir = release_slots::resolve_active_release_dir(&install_dir);
                return Some((script, slot_dir));
            }
        }
    }

    // 2. Fallback to legacy flat install paths
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            let p0 = parent.join("bridge_server.py");
            if p0.is_file() {
                return Some((p0, None));
            }
            let p1 = parent.join("desktop/bridge_server.py");
            if p1.is_file() {
                return Some((p1, None));
            }
            let p2 = parent.join("../../../desktop/bridge_server.py");
            if p2.is_file() {
                return Some((p2, None));
            }
            let p3 = parent.join("../../../../desktop/bridge_server.py");
            if p3.is_file() {
                return Some((p3, None));
            }
            let p4 = parent.join("../../desktop/bridge_server.py");
            if p4.is_file() {
                return Some((p4, None));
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
            return Some((p.to_path_buf(), None));
        }
    }
    let local_app = std::env::var("LOCALAPPDATA").unwrap_or_default();
    if !local_app.is_empty() {
        for prog in ["HUGUR", "PAI"] {
            let root = Path::new(&local_app).join(format!("Programs/{}", prog));
            if let Some((script, from_slot)) = release_slots::resolve_bridge_script_from_root(&root)
            {
                let slot_dir = if from_slot {
                    release_slots::resolve_active_release_dir(&root)
                } else {
                    None
                };
                return Some((script, slot_dir));
            }
        }
    }
    None
}

fn spawn_bridge_once(
    script: &Path,
    active_release_dir: Option<&Path>,
) -> (
    Option<Child>,
    Option<win32::BridgeJobObject>,
    u16,
    String,
    bool,
) {
    let token = generate_token_or_panic();
    let py_bin = resolve_python_path();
    let host_pid = std::process::id().to_string();

    let mut cmd = Command::new(&py_bin);
    cmd.arg(script);
    cmd.arg("--port");
    cmd.arg("0");
    cmd.arg("--parent-pid");
    cmd.arg(&host_pid);
    cmd.env("PAI_BRIDGE_TOKEN", &token);
    cmd.env("HUGUR_APP_PID", std::process::id().to_string());
    cmd.env("PAI_PARENT_PID", &host_pid);
    cmd.env("PAI_APP_PID", &host_pid);
    if let Ok(exe) = std::env::current_exe() {
        cmd.env("PAI_LAUNCH_EXE", &exe);
        cmd.env("HUGUR_APP_EXE", exe);
    }
    if let Some(rel_dir) = active_release_dir {
        cmd.env("PAI_ACTIVE_RELEASE_DIR", rel_dir);
    } else {
        cmd.env_remove("PAI_ACTIVE_RELEASE_DIR");
    }

    if let Some(script_dir) = script.parent() {
        cmd.current_dir(script_dir);
    }

    #[cfg(windows)]
    cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
    cmd.stdout(std::process::Stdio::piped());

    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(_) => return (None, None, 8765, token, false),
    };

    let job_guard = win32::attach_child_to_kill_on_close_job(&child);
    let mut actual_port = DEFAULT_BRIDGE_PORT;
    let mut ready = false;

    if let Some(stdout) = child.stdout.take() {
        let mut reader = BufReader::new(stdout);
        if let Some(port) = try_read_bridge_port_from_reader(&mut reader) {
            actual_port = port;
            ready = true;
        }

        std::thread::spawn(move || {
            let mut buf = [0u8; 1024];
            let mut r = reader.into_inner();
            while let Ok(n) = r.read(&mut buf) {
                if n == 0 {
                    break;
                }
            }
        });
    }

    if !ready {
        let _ = child.kill();
        return (None, None, 8765, token, false);
    }

    (Some(child), job_guard, actual_port, token, true)
}

fn spawn_bridge_daemon() -> (Option<Child>, Option<win32::BridgeJobObject>, u16, String) {
    let install_dir = resolve_install_dir();

    for attempt in 0..2 {
        let (script, active_rel) = match resolve_bridge_script() {
            Some(pair) => pair,
            None => return (None, None, 8765, generate_token_or_panic()),
        };

        let (child, job, port, token, ready) = spawn_bridge_once(&script, active_rel.as_deref());
        if ready {
            if let Some(ref root) = install_dir {
                let _ = release_slots::prune_old_releases(root);
            }
            return (child, job, port, token);
        }

        // Automatic rollback if a newly activated release slot failed readiness check
        if attempt == 0 && active_rel.is_some() {
            if let Some(ref root) = install_dir {
                if let Some(prev) = release_slots::rollback_current_release(root) {
                    eprintln!(
                        "[Tauri] Bridge readiness failed; rolled back active release to v{prev}."
                    );
                    continue;
                }
            }
        }
        break;
    }

    (None, None, 8765, generate_token_or_panic())
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            let state = app.state::<AppState>();
            if !state.is_main_revealed() {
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
            bridge_child: Mutex::new(None),
            bridge_job: Mutex::new(None),
            close_to_tray: Mutex::new(true),
            bridge_port: Mutex::new(0),
            bridge_token: Mutex::new(String::new()),
            main_revealed: AtomicBool::new(false),
        })
        .invoke_handler(tauri::generate_handler![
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
        ])
        .setup(|app| {
            // Spawn bridge strictly inside .setup() so secondary single-instance launches exit without creating a child process
            let (bridge_proc, bridge_job, port, token) = spawn_bridge_daemon();
            {
                let state = app.state::<AppState>();
                if let Ok(mut lock) = state.bridge_child.lock() {
                    *lock = bridge_proc;
                }
                if let Ok(mut lock) = state.bridge_job.lock() {
                    *lock = bridge_job;
                }
                if let Ok(mut lock) = state.bridge_port.lock() {
                    *lock = port;
                }
                if let Ok(mut lock) = state.bridge_token.lock() {
                    *lock = token;
                };
            }
            if let Some(window) = app.get_webview_window("main") {
                win32::apply_native_titlebar_theme(&window, true);
            }
            // Fail-safe startup watchdog: reveal main window after 14s even if frontend resource gate stalls
            let watchdog_handle = app.handle().clone();
            std::thread::spawn(move || {
                std::thread::sleep(Duration::from_secs(14));
                let state = watchdog_handle.state::<AppState>();
                if !state.is_main_revealed() {
                    reveal_main_and_close_splash(&watchdog_handle);
                }
            });
            let active_ver = resolve_active_version();
            let status_i = MenuItemBuilder::with_id(
                "status",
                format!("HUGUR Studio v{} (Active)", active_ver),
            )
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

            let tray_icon = app.default_window_icon().cloned();
            #[cfg(windows)]
            let tray_icon =
                tray_icon.or_else(|| tauri::image::Image::from_app_icon_resource(32).ok());
            let tray_icon = tray_icon.unwrap_or_else(|| {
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
    use std::io::Cursor;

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
    fn parse_bridge_ready_port_handles_valid_and_invalid_lines() {
        assert_eq!(
            parse_bridge_ready_port(r#"PAI_BRIDGE_READY {"port": 49152}"#),
            Some(49152)
        );
        assert_eq!(
            parse_bridge_ready_port(r#"[INFO] boot PAI_BRIDGE_READY {"port":8766,"ok":true}"#),
            Some(8766)
        );
        // Reject missing marker, malformed JSON, zero port, and out-of-range u16
        assert_eq!(parse_bridge_ready_port(r#"{"port": 8765}"#), None);
        assert_eq!(parse_bridge_ready_port("PAI_BRIDGE_READY not-json"), None);
        assert_eq!(
            parse_bridge_ready_port(r#"PAI_BRIDGE_READY {"port": 0}"#),
            None
        );
        assert_eq!(
            parse_bridge_ready_port(r#"PAI_BRIDGE_READY {"port": 70000}"#),
            None
        );
        assert_eq!(
            parse_bridge_ready_port(r#"PAI_BRIDGE_READY {"port": "8765"}"#),
            None
        );
    }

    #[test]
    fn read_bridge_port_from_reader_parses_stream_and_respects_bounds() {
        let output =
            "starting python bridge...\nloading modules\nPAI_BRIDGE_READY {\"port\": 51234}\nextra\n";
        let mut cursor = Cursor::new(output.as_bytes());
        assert_eq!(try_read_bridge_port_from_reader(&mut cursor), Some(51234));

        let mut empty = Cursor::new(b"");
        assert_eq!(try_read_bridge_port_from_reader(&mut empty), None);

        // Exceeding BRIDGE_STDOUT_MAX_LINES without marker returns None (fails closed)
        let mut noisy = String::new();
        for _ in 0..(BRIDGE_STDOUT_MAX_LINES + 5) {
            noisy.push_str("log line\n");
        }
        noisy.push_str("PAI_BRIDGE_READY {\"port\": 59999}\n");
        let mut noisy_cursor = Cursor::new(noisy.as_bytes());
        assert_eq!(try_read_bridge_port_from_reader(&mut noisy_cursor), None);
    }

    #[test]
    fn app_state_manages_config_tray_and_reveal_flags() {
        let state = AppState::new(None, 54321, "test-token-123".to_string());
        let cfg = state.bridge_config().expect("bridge_config should succeed");
        assert_eq!(
            cfg,
            BridgeConfig {
                port: 54321,
                token: "test-token-123".to_string(),
            }
        );

        assert!(state.should_close_to_tray());
        state.set_close_to_tray(false);
        assert!(!state.should_close_to_tray());
        state.set_close_to_tray(true);
        assert!(state.should_close_to_tray());

        assert!(!state.is_main_revealed());
        state.mark_main_revealed();
        assert!(state.is_main_revealed());
    }

    #[test]
    fn engine_status_payload_formats_loopback_and_metadata() {
        let state = AppState::new(None, 49200, "tok".to_string());
        let payload = state
            .engine_status_payload("1.6.0".to_string())
            .expect("engine_status_payload should succeed");
        assert_eq!(payload["status"], "ready");
        assert_eq!(payload["version"], "1.6.0");
        assert_eq!(payload["framework"], "Tauri 2.0 (Rust)");
        assert_eq!(payload["loopback"], "127.0.0.1:49200");
    }

    #[test]
    fn build_startup_progress_payload_clamps_percent() {
        let normal = build_startup_progress_payload("Loading models".to_string(), 45);
        assert_eq!(normal["stage"], "Loading models");
        assert_eq!(normal["percent"], 45);

        let clamped = build_startup_progress_payload("Ready".to_string(), 250);
        assert_eq!(clamped["percent"], 100);
    }

    #[test]
    fn resolve_version_from_base_dir_prefers_hugur_then_pai_then_default() {
        let unique = format!(
            "hugur_tauri_test_{}_{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        );
        let base = std::env::temp_dir().join(unique);
        std::fs::create_dir_all(base.join("Programs/PAI")).unwrap();
        std::fs::write(base.join("Programs/PAI/VERSION"), "1.4.9\n").unwrap();

        assert_eq!(resolve_version_from_base_dir(Some(&base)), "1.4.9");

        std::fs::create_dir_all(base.join("Programs/HUGUR")).unwrap();
        std::fs::write(base.join("Programs/HUGUR/VERSION"), "  2.0.0-rc.1 \n").unwrap();
        assert_eq!(resolve_version_from_base_dir(Some(&base)), "2.0.0-rc.1");

        std::fs::write(base.join("Programs/HUGUR/VERSION"), "   \n").unwrap();
        assert_eq!(resolve_version_from_base_dir(Some(&base)), "1.4.9");

        assert_eq!(resolve_version_from_base_dir(None), DEFAULT_APP_VERSION);
        let _ = std::fs::remove_dir_all(&base);
    }
}
