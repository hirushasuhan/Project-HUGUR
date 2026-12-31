// Prevents additional console window on Windows in release
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
#![deny(unsafe_code)]

mod platform_win32;
mod release_slots;

use platform_win32::{
    apply_native_titlebar_theme, attach_child_to_kill_on_close_job, BridgeJobObject,
};
use std::io::{BufRead, BufReader, Read};
use std::path::{Path, PathBuf};
use std::process::{Child, Command};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant};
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
    bridge_job: Mutex<Option<BridgeJobObject>>,
    close_to_tray: Mutex<bool>,
    bridge_port: Mutex<u16>,
    bridge_token: Mutex<String>,
    main_revealed: AtomicBool,
}

const EVENT_WINDOW_HIDDEN: &str = "hugur://window-hidden";
const EVENT_WINDOW_SHOWN: &str = "hugur://window-shown";

/// Returns true only for trusted local HUGUR Studio origins permitted to request microphone capture.
pub(crate) fn is_allowed_local_media_origin(uri: &str) -> bool {
    let trimmed = uri.trim();
    if trimmed.is_empty() {
        return false;
    }
    let lower = trimmed.to_ascii_lowercase();
    if lower == "tauri://localhost"
        || lower.starts_with("tauri://localhost/")
        || lower == "http://tauri.localhost"
        || lower.starts_with("http://tauri.localhost/")
        || lower == "https://tauri.localhost"
        || lower.starts_with("https://tauri.localhost/")
    {
        return true;
    }
    if let Some(rest) = lower.strip_prefix("http://127.0.0.1") {
        if rest.is_empty() || rest.starts_with('/') {
            return true;
        }
        if let Some(after_colon) = rest.strip_prefix(':') {
            let port_part = after_colon.split('/').next().unwrap_or("");
            return !port_part.is_empty()
                && port_part.len() <= 5
                && port_part.bytes().all(|b| b.is_ascii_digit())
                && port_part.parse::<u16>().map(|p| p > 0).unwrap_or(false);
        }
    }
    false
}

#[cfg(windows)]
fn configure_webview_microphone_permissions(window: &tauri::WebviewWindow) {
    platform_win32::configure_webview_microphone_permissions(window);
}

#[cfg(target_os = "linux")]
fn configure_webview_microphone_permissions(window: &tauri::WebviewWindow) {
    use webkit2gtk::glib::object::Cast;
    use webkit2gtk::{
        PermissionRequestExt, UserMediaPermissionRequest, UserMediaPermissionRequestExt, WebViewExt,
    };

    let _ = window.with_webview(|platform_webview| {
        let webview = platform_webview.inner();
        webview.connect_permission_request(|wv, request| {
            if let Ok(media_req) = request.clone().downcast::<UserMediaPermissionRequest>() {
                let is_audio_only =
                    media_req.is_for_audio_device() && !media_req.is_for_video_device();
                let uri = wv.uri().map(|u| u.to_string()).unwrap_or_default();
                if is_audio_only && is_allowed_local_media_origin(&uri) {
                    request.allow();
                } else {
                    request.deny();
                }
                return true;
            }
            false
        });
    });
}

#[cfg(not(any(windows, target_os = "linux")))]
fn configure_webview_microphone_permissions(_window: &tauri::WebviewWindow) {}

#[cfg(test)]
fn is_valid_tauri_event_name(name: &str) -> bool {
    !name.is_empty()
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'/' | b':' | b'_'))
}

fn emit_window_hidden<E: Emitter<tauri::Wry>>(target: &E, source: &str) {
    let _ = target.emit(
        EVENT_WINDOW_HIDDEN,
        serde_json::json!({
            "visible": false,
            "source": source,
        }),
    );
}

fn emit_window_shown<E: Emitter<tauri::Wry>>(target: &E, source: &str) {
    let _ = target.emit(
        EVENT_WINDOW_SHOWN,
        serde_json::json!({
            "visible": true,
            "source": source,
        }),
    );
}

trait RevealableWindow {
    fn reveal_show(&self) -> tauri::Result<()>;
    fn reveal_unminimize(&self) -> tauri::Result<()>;
    fn reveal_set_focus(&self) -> tauri::Result<()>;
    fn emit_window_shown(&self, source: &str);
}

impl RevealableWindow for tauri::Window {
    fn reveal_show(&self) -> tauri::Result<()> {
        self.show()
    }

    fn reveal_unminimize(&self) -> tauri::Result<()> {
        self.unminimize()
    }

    fn reveal_set_focus(&self) -> tauri::Result<()> {
        self.set_focus()
    }

    fn emit_window_shown(&self, source: &str) {
        emit_window_shown(self, source);
    }
}

impl RevealableWindow for tauri::WebviewWindow {
    fn reveal_show(&self) -> tauri::Result<()> {
        self.show()
    }

    fn reveal_unminimize(&self) -> tauri::Result<()> {
        self.unminimize()
    }

    fn reveal_set_focus(&self) -> tauri::Result<()> {
        self.set_focus()
    }

    fn emit_window_shown(&self, source: &str) {
        emit_window_shown(self, source);
    }
}

fn reveal_window<W: RevealableWindow>(window: &W, source: &str) {
    let _ = window.reveal_show();
    let _ = window.reveal_unminimize();
    let _ = window.reveal_set_focus();
    window.emit_window_shown(source);
}

trait ControllableWindow: RevealableWindow {
    fn window_minimize(&self) -> tauri::Result<()>;
    fn window_is_maximized(&self) -> tauri::Result<bool>;
    fn window_maximize(&self) -> tauri::Result<()>;
    fn window_unmaximize(&self) -> tauri::Result<()>;
    fn window_hide(&self) -> tauri::Result<()>;
    fn emit_window_hidden(&self, source: &str);
}

impl ControllableWindow for tauri::Window {
    fn window_minimize(&self) -> tauri::Result<()> {
        self.minimize()
    }

    fn window_is_maximized(&self) -> tauri::Result<bool> {
        self.is_maximized()
    }

    fn window_maximize(&self) -> tauri::Result<()> {
        self.maximize()
    }

    fn window_unmaximize(&self) -> tauri::Result<()> {
        self.unmaximize()
    }

    fn window_hide(&self) -> tauri::Result<()> {
        self.hide()
    }

    fn emit_window_hidden(&self, source: &str) {
        emit_window_hidden(self, source);
    }
}

trait ThemeableWindow {
    fn apply_theme(&self, dark: bool);
}

impl ThemeableWindow for tauri::WebviewWindow {
    fn apply_theme(&self, dark: bool) {
        apply_native_titlebar_theme(self, dark);
    }
}

trait ProcessExiter {
    fn exit_process(&self, code: i32);
}

struct StdProcessExiter;

impl ProcessExiter for StdProcessExiter {
    fn exit_process(&self, code: i32) {
        std::process::exit(code);
    }
}

trait JsonEventEmitter {
    fn emit(&self, event: &str, payload: serde_json::Value);
}

impl JsonEventEmitter for tauri::AppHandle {
    fn emit(&self, event: &str, payload: serde_json::Value) {
        let _ = Emitter::emit(self, event, payload);
    }
}

trait AppWindowController {
    fn reveal_main(&self, source: &str);
    fn close_splash(&self);
}

impl AppWindowController for tauri::AppHandle {
    fn reveal_main(&self, source: &str) {
        reveal_main_window(self, source);
    }

    fn close_splash(&self) {
        if let Some(splash_win) = self.get_webview_window("splash") {
            let _ = splash_win.close();
        }
    }
}

fn reveal_main_window(app: &tauri::AppHandle, source: &str) {
    if let Some(window) = app.get_webview_window("main") {
        reveal_window(&window, source);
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
        // Fail closed at startup: bridge must never start without a CSPRNG token.
        #[allow(clippy::panic)]
        {
            panic!(
                "Fatal: cannot start HUGUR bridge without a cryptographically random token: {err}"
            );
        }
    })
}

fn get_bridge_config_core(state: &AppState) -> Result<BridgeConfig, String> {
    let port = *state.bridge_port.lock().map_err(|e| e.to_string())?;
    let token = state
        .bridge_token
        .lock()
        .map_err(|e| e.to_string())?
        .clone();
    Ok(BridgeConfig { port, token })
}

#[tauri::command]
fn get_bridge_config(state: tauri::State<AppState>) -> Result<BridgeConfig, String> {
    get_bridge_config_core(&state)
}

fn set_close_behavior_core(to_tray: bool, state: &AppState) {
    if let Ok(mut lock) = state.close_to_tray.lock() {
        *lock = to_tray;
    }
}

#[tauri::command]
fn set_close_behavior(to_tray: bool, state: tauri::State<AppState>) {
    set_close_behavior_core(to_tray, &state);
}

fn set_window_theme_core<W: ThemeableWindow>(window: &W, dark: bool) {
    window.apply_theme(dark);
}

#[tauri::command]
fn set_window_theme(window: tauri::WebviewWindow, dark: bool) {
    set_window_theme_core(&window, dark);
}

fn local_appdata_install_roots_from(local_app: Option<&str>) -> Vec<PathBuf> {
    let Some(trimmed) = local_app.map(str::trim).filter(|s| !s.is_empty()) else {
        return Vec::new();
    };
    let base = Path::new(trimmed);
    ["HUGUR", "PAI"]
        .into_iter()
        .map(|prog| base.join("Programs").join(prog))
        .collect()
}

fn local_appdata_install_roots() -> Vec<PathBuf> {
    let local_app = std::env::var("LOCALAPPDATA").ok();
    local_appdata_install_roots_from(local_app.as_deref())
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
    for cand in local_appdata_install_roots() {
        if cand.is_dir() {
            return Some(cand);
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

fn resolve_active_version() -> String {
    if let Some(install_dir) = resolve_install_dir() {
        if let Some(v) = release_slots::resolve_version_from_root(&install_dir) {
            return v;
        }
    }
    for root in local_appdata_install_roots() {
        if let Some(v) = release_slots::resolve_version_from_root(&root) {
            return v;
        }
    }
    env!("CARGO_PKG_VERSION").to_string()
}

fn get_engine_status_core(state: &AppState, ver: String) -> Result<serde_json::Value, String> {
    let port = *state.bridge_port.lock().map_err(|e| e.to_string())?;
    Ok(serde_json::json!({
        "status": "ready",
        "version": ver,
        "framework": "Tauri 2.0 (Rust)",
        "loopback": format!("127.0.0.1:{}", port)
    }))
}

#[tauri::command]
fn get_engine_status(state: tauri::State<AppState>) -> Result<serde_json::Value, String> {
    get_engine_status_core(&state, resolve_active_version())
}

fn app_window_minimize_core<W: ControllableWindow>(window: &W) {
    let _ = window.window_minimize();
}

#[tauri::command]
fn app_window_minimize(window: tauri::Window) {
    app_window_minimize_core(&window);
}

fn app_window_unminimize_core<W: RevealableWindow>(window: &W) {
    reveal_window(window, "app_window_unminimize");
}

#[tauri::command]
fn app_window_unminimize(window: tauri::Window) {
    app_window_unminimize_core(&window);
}

fn app_window_toggle_maximize_core<W: ControllableWindow>(window: &W) {
    if let Ok(is_max) = window.window_is_maximized() {
        if is_max {
            let _ = window.window_unmaximize();
        } else {
            let _ = window.window_maximize();
        }
    }
}

#[tauri::command]
fn app_window_toggle_maximize(window: tauri::Window) {
    app_window_toggle_maximize_core(&window);
}

fn terminate_bridge_child(child: &mut Child) {
    let _ = child.kill();
    let _ = child.wait();
}

fn shutdown_bridge_child(state: &AppState) {
    if let Ok(mut lock) = state.bridge_child.lock() {
        if let Some(mut child) = lock.take() {
            terminate_bridge_child(&mut child);
        }
    }
}

fn app_window_close_core<W: ControllableWindow, P: ProcessExiter>(
    window: &W,
    state: &AppState,
    exiter: &P,
) {
    let to_tray = state.close_to_tray.lock().map(|l| *l).unwrap_or(true);
    if to_tray {
        let _ = window.window_hide();
        window.emit_window_hidden("app_window_close");
    } else {
        shutdown_bridge_child(state);
        exiter.exit_process(0);
    }
}

#[tauri::command]
fn app_window_close(window: tauri::Window, state: tauri::State<AppState>) {
    app_window_close_core(&window, &state, &StdProcessExiter);
}

fn app_window_exit_core<P: ProcessExiter>(state: &AppState, exiter: &P) {
    shutdown_bridge_child(state);
    exiter.exit_process(0);
}

#[tauri::command]
fn app_window_exit(state: tauri::State<AppState>) {
    app_window_exit_core(&state, &StdProcessExiter);
}

fn reveal_main_and_close_splash_core<C: AppWindowController>(state: &AppState, controller: &C) {
    state.main_revealed.store(true, Ordering::SeqCst);
    controller.reveal_main("reveal_main_and_close_splash");
    controller.close_splash();
}

fn reveal_main_and_close_splash(app: &tauri::AppHandle) {
    let state = app.state::<AppState>();
    reveal_main_and_close_splash_core(&state, app);
}

fn set_startup_progress_core<E: JsonEventEmitter>(emitter: &E, stage: String, percent: u8) {
    emitter.emit(
        "hugur-startup-progress",
        serde_json::json!({
            "stage": stage,
            "percent": percent.min(100),
        }),
    );
}

#[tauri::command]
fn set_startup_progress(app: tauri::AppHandle, stage: String, percent: u8) {
    set_startup_progress_core(&app, stage, percent);
}

fn app_window_ready_core<C: AppWindowController>(state: &AppState, controller: &C) {
    reveal_main_and_close_splash_core(state, controller);
}

#[tauri::command]
fn app_window_ready(app: tauri::AppHandle) {
    let state = app.state::<AppState>();
    app_window_ready_core(&state, &app);
}

fn has_explicit_install_dir_override() -> bool {
    ["HUGUR_INSTALL_DIR", "PAI_INSTALL_DIR"].iter().any(|k| {
        std::env::var(k)
            .ok()
            .map(|v| !v.trim().is_empty())
            .unwrap_or(false)
    })
}

fn resolve_python_path() -> PathBuf {
    let explicit_override = has_explicit_install_dir_override();
    if let Some(root) = resolve_install_dir() {
        let pyw = root.join("python/pythonw.exe");
        if pyw.is_file() {
            return pyw;
        }
        let py = root.join("python/python.exe");
        if py.is_file() {
            return py;
        }
    }
    if !explicit_override {
        for root in local_appdata_install_roots() {
            let pyw = root.join("python/pythonw.exe");
            if pyw.is_file() {
                return pyw;
            }
            let py = root.join("python/python.exe");
            if py.is_file() {
                return py;
            }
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

fn normalize_script_path(path: &Path) -> PathBuf {
    if let Ok(canonical) = std::fs::canonicalize(path) {
        return canonical;
    }
    if path.is_absolute() {
        return path.to_path_buf();
    }
    std::env::current_dir()
        .map(|cwd| cwd.join(path))
        .unwrap_or_else(|_| path.to_path_buf())
}

fn script_working_dir(script: &Path) -> Option<&Path> {
    script.parent().filter(|p| !p.as_os_str().is_empty())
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
            return Some((normalize_script_path(p), None));
        }
    }
    for root in local_appdata_install_roots() {
        if let Some((script, from_slot)) = release_slots::resolve_bridge_script_from_root(&root) {
            let slot_dir = if from_slot {
                release_slots::resolve_active_release_dir(&root)
            } else {
                None
            };
            return Some((script, slot_dir));
        }
    }
    None
}

const BRIDGE_STARTUP_TIMEOUT: Duration = Duration::from_secs(15);

fn parse_bridge_ready_port(line: &str) -> Option<u16> {
    let idx = line.find("PAI_BRIDGE_READY")?;
    let rest = &line[idx + "PAI_BRIDGE_READY".len()..];
    let val = serde_json::from_str::<serde_json::Value>(rest.trim()).ok()?;
    let port = val.get("port")?.as_u64()?;
    let port_u16 = u16::try_from(port).ok()?;
    if port_u16 == 0 {
        return None;
    }
    Some(port_u16)
}

fn wait_for_bridge_ready_port<R: Read + Send + 'static>(
    stdout: R,
    timeout: Duration,
) -> Option<u16> {
    let (tx, rx) = std::sync::mpsc::channel();
    let deadline = Instant::now().checked_add(timeout);
    std::thread::spawn(move || {
        let mut reader = BufReader::new(stdout);
        let mut line_buf = Vec::new();
        let mut found_port = None;
        loop {
            if deadline.is_some_and(|d| Instant::now() >= d) {
                break;
            }
            line_buf.clear();
            match reader.read_until(b'\n', &mut line_buf) {
                Ok(0) => break,
                Ok(_) => {
                    if deadline.is_some_and(|d| Instant::now() >= d) {
                        break;
                    }
                    let line = String::from_utf8_lossy(&line_buf);
                    if let Some(port) = parse_bridge_ready_port(&line) {
                        found_port = Some(port);
                        break;
                    }
                }
                Err(_) => break,
            }
        }

        let _ = tx.send(found_port);

        let mut buf = [0u8; 1024];
        let mut r = reader.into_inner();
        while let Ok(n) = r.read(&mut buf) {
            if n == 0 {
                break;
            }
        }
    });

    rx.recv_timeout(timeout).ok().flatten()
}

fn build_bridge_pythonpath(
    resolved_script: &Path,
    active_release_dir: Option<&Path>,
    existing_pythonpath: Option<&std::ffi::OsStr>,
) -> Option<std::ffi::OsString> {
    let mut entries: Vec<PathBuf> = Vec::new();
    let mut push_unique = |candidate: PathBuf| {
        if candidate.as_os_str().is_empty() {
            return;
        }
        if !entries.iter().any(|existing| existing == &candidate) {
            entries.push(candidate);
        }
    };

    if let Some(rel_dir) = active_release_dir {
        push_unique(rel_dir.to_path_buf());
    }

    if let Some(script_dir) = script_working_dir(resolved_script) {
        push_unique(script_dir.to_path_buf());
        let is_desktop_dir = script_dir
            .file_name()
            .and_then(|name| name.to_str())
            .map(|name| name.eq_ignore_ascii_case("desktop"))
            .unwrap_or(false);
        if is_desktop_dir {
            if let Some(repo_root) = script_dir.parent().filter(|p| !p.as_os_str().is_empty()) {
                push_unique(repo_root.to_path_buf());
            }
        }
    }

    if let Some(existing) = existing_pythonpath {
        if !existing.is_empty() {
            for path in std::env::split_paths(existing) {
                push_unique(path);
            }
        }
    }

    if entries.is_empty() {
        return None;
    }
    std::env::join_paths(entries).ok()
}

// Pass package root and script path strictly via sys.argv (no code interpolation).
// Works identically on standard Python and Windows embeddable Python (where ._pth ignores PYTHONPATH).
const BRIDGE_BOOTSTRAP_CODE: &str = "import runpy, sys; root, script = sys.argv[1], sys.argv[2]; sys.argv = [script] + sys.argv[3:]; sys.path.insert(0, root); runpy.run_path(script, run_name='__main__')";

fn bridge_package_root(script: &Path) -> Option<PathBuf> {
    let script_dir = script_working_dir(script)?;
    if script_dir.file_name().and_then(|n| n.to_str()) == Some("desktop") {
        if let Some(parent) = script_dir.parent() {
            if !parent.as_os_str().is_empty() {
                return Some(parent.to_path_buf());
            }
        }
    }
    Some(script_dir.to_path_buf())
}

fn spawn_bridge_once(
    script: &Path,
    active_release_dir: Option<&Path>,
) -> (Option<Child>, Option<BridgeJobObject>, u16, String, bool) {
    let token = generate_token_or_panic();
    let py_bin = resolve_python_path();
    let host_pid = std::process::id().to_string();

    let resolved_script = if script.is_relative() {
        normalize_script_path(script)
    } else {
        script.to_path_buf()
    };

    let mut cmd = Command::new(&py_bin);
    if let Some(package_root) = bridge_package_root(&resolved_script) {
        cmd.arg("-c");
        cmd.arg(BRIDGE_BOOTSTRAP_CODE);
        cmd.arg(&package_root);
        cmd.arg(&resolved_script);
        cmd.current_dir(&package_root);
    } else {
        cmd.arg(&resolved_script);
        if let Some(script_dir) = script_working_dir(&resolved_script) {
            cmd.current_dir(script_dir);
        }
    }
    cmd.arg("--port");
    cmd.arg("0");
    cmd.arg("--parent-pid");
    cmd.arg(&host_pid);
    cmd.env("PAI_BRIDGE_TOKEN", &token);
    cmd.env("PYTHONDONTWRITEBYTECODE", "1");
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

    let existing_pythonpath = std::env::var_os("PYTHONPATH");
    if let Some(pythonpath) = build_bridge_pythonpath(
        &resolved_script,
        active_release_dir,
        existing_pythonpath.as_deref(),
    ) {
        cmd.env("PYTHONPATH", pythonpath);
    }
    #[cfg(windows)]
    cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
    cmd.stdout(std::process::Stdio::piped());

    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(_) => return (None, None, 8765, token, false),
    };

    let job_guard = attach_child_to_kill_on_close_job(&child);
    let ready_port = child
        .stdout
        .take()
        .and_then(|stdout| wait_for_bridge_ready_port(stdout, BRIDGE_STARTUP_TIMEOUT));

    let Some(actual_port) = ready_port else {
        terminate_bridge_child(&mut child);
        return (None, None, 8765, token, false);
    };

    (Some(child), job_guard, actual_port, token, true)
}

fn spawn_bridge_daemon() -> (Option<Child>, Option<BridgeJobObject>, u16, String) {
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

fn fallback_app_icon_resource<'a>() -> Option<tauri::image::Image<'a>> {
    #[cfg(windows)]
    {
        tauri::image::Image::from_app_icon_resource(32).ok()
    }
    #[cfg(not(windows))]
    {
        None
    }
}

fn main() {
    let run_result = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            let state = app.state::<AppState>();
            if !state.main_revealed.load(Ordering::SeqCst) {
                if let Some(splash) = app.get_webview_window("splash") {
                    let _ = splash.show();
                    let _ = splash.set_focus();
                    return;
                }
            }
            reveal_main_window(app, "single_instance");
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
                apply_native_titlebar_theme(&window, true);
                configure_webview_microphone_permissions(&window);
            }
            // Fail-safe startup watchdog: reveal main window after 6s even if frontend resource gate stalls
            let watchdog_handle = app.handle().clone();
            std::thread::spawn(move || {
                std::thread::sleep(Duration::from_secs(6));
                let state = watchdog_handle.state::<AppState>();
                if !state.main_revealed.load(Ordering::SeqCst) {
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
                        reveal_main_window(app, "tray_menu_show");
                    }
                    "quit" => {
                        let state = app.state::<AppState>();
                        shutdown_bridge_child(&state);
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
                        reveal_main_window(tray.app_handle(), "tray_left_click");
                    }
                });

            let tray_icon = app
                .default_window_icon()
                .cloned()
                .or_else(fallback_app_icon_resource)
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
                        emit_window_hidden(window, "close_requested");
                    } else {
                        shutdown_bridge_child(&state);
                    }
                }
                tauri::WindowEvent::Destroyed => {
                    if window.label() == "splash" {
                        return;
                    }
                    let state = window.state::<AppState>();
                    shutdown_bridge_child(&state);
                }
                _ => {}
            }
        })
        .run(tauri::generate_context!());
    if let Err(err) = run_result {
        eprintln!("error while running HUGUR Studio Tauri application: {err}");
        std::process::exit(1);
    }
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
    fn parse_bridge_ready_port_accepts_valid_payloads() {
        assert_eq!(
            parse_bridge_ready_port(r#"PAI_BRIDGE_READY {"port": 8765}"#),
            Some(8765)
        );
        assert_eq!(
            parse_bridge_ready_port(r#"[info] PAI_BRIDGE_READY {"port": 49152, "ok": true}"#),
            Some(49152)
        );
    }

    #[test]
    fn parse_bridge_ready_port_rejects_invalid_and_out_of_range_payloads() {
        assert_eq!(parse_bridge_ready_port("unrelated log line"), None);
        assert_eq!(parse_bridge_ready_port("PAI_BRIDGE_READY not-json"), None);
        assert_eq!(parse_bridge_ready_port(r#"PAI_BRIDGE_READY {}"#), None);
        assert_eq!(
            parse_bridge_ready_port(r#"PAI_BRIDGE_READY {"port": 0}"#),
            None
        );
        assert_eq!(
            parse_bridge_ready_port(r#"PAI_BRIDGE_READY {"port": 70000}"#),
            None
        );
    }

    #[test]
    fn resolve_python_path_returns_executable_name() {
        let py = resolve_python_path();
        let file_name = py.file_name().and_then(|n| n.to_str()).unwrap_or_default();
        assert!(
            matches!(file_name, "pythonw.exe" | "python.exe" | "python3"),
            "unexpected python executable name: {file_name}"
        );
    }

    #[test]
    fn bridge_config_serializes_port_and_token() {
        let cfg = BridgeConfig {
            port: 9123,
            token: "test-token".to_string(),
        };
        let val = serde_json::to_value(&cfg).expect("serialize BridgeConfig");
        assert_eq!(val["port"], 9123);
        assert_eq!(val["token"], "test-token");
    }

    #[test]
    fn test_window_lifecycle_event_names_are_valid() {
        assert_eq!(EVENT_WINDOW_HIDDEN, "hugur://window-hidden");
        assert_eq!(EVENT_WINDOW_SHOWN, "hugur://window-shown");
        assert!(
            is_valid_tauri_event_name(EVENT_WINDOW_HIDDEN),
            "window-hidden event name must be valid for Tauri Emitter"
        );
        assert!(
            is_valid_tauri_event_name(EVENT_WINDOW_SHOWN),
            "window-shown event name must be valid for Tauri Emitter"
        );
        assert!(
            !is_valid_tauri_event_name("invalid event name"),
            "spaces must be rejected by Tauri event name validation"
        );
    }

    #[test]
    fn test_allowed_local_media_origin_accepts_only_local_studio_origins() {
        assert!(is_allowed_local_media_origin("tauri://localhost"));
        assert!(is_allowed_local_media_origin(
            "tauri://localhost/index.html"
        ));
        assert!(is_allowed_local_media_origin("http://tauri.localhost/"));
        assert!(is_allowed_local_media_origin(
            "https://tauri.localhost/index.html"
        ));
        assert!(is_allowed_local_media_origin("http://127.0.0.1:8765/"));
        assert!(is_allowed_local_media_origin("http://127.0.0.1/index.html"));

        // Negative controls: remote, evil-prefix, invalid port, or empty origins must be denied
        assert!(!is_allowed_local_media_origin(""));
        assert!(!is_allowed_local_media_origin("https://example.com"));
        assert!(!is_allowed_local_media_origin("http://127.0.0.1.evil.com/"));
        assert!(!is_allowed_local_media_origin("http://127.0.0.1:0/"));
        assert!(!is_allowed_local_media_origin("http://127.0.0.1:70000/"));
        assert!(!is_allowed_local_media_origin(
            "https://tauri.localhost.evil.com/"
        ));
        assert!(!is_allowed_local_media_origin("file:///etc/passwd"));
    }

    #[test]
    fn normalize_script_path_resolves_existing_and_fallback_relative_paths() {
        let existing_rel = Path::new("src/main.rs");
        assert!(
            existing_rel.is_file(),
            "expected src/main.rs to exist relative to crate manifest dir"
        );
        let resolved_existing = normalize_script_path(existing_rel);
        assert!(
            resolved_existing.is_absolute(),
            "existing relative script path must be normalized to an absolute path: {:?}",
            resolved_existing
        );
        assert!(resolved_existing.ends_with(existing_rel));
        assert!(script_working_dir(&resolved_existing).is_some());

        let missing_nested = Path::new("desktop/nonexistent_bridge_server.py");
        let resolved_nested = normalize_script_path(missing_nested);
        assert!(
            resolved_nested.is_absolute(),
            "fallback relative path must join with current_dir when canonicalize fails: {:?}",
            resolved_nested
        );
        assert!(resolved_nested.ends_with(missing_nested));
        assert!(script_working_dir(&resolved_nested).is_some());

        let bare_filename = Path::new("nonexistent_bridge_server.py");
        assert_eq!(
            script_working_dir(bare_filename),
            None,
            "bare relative filename must not produce an empty working directory"
        );
        let resolved_bare = normalize_script_path(bare_filename);
        assert!(resolved_bare.is_absolute());
        assert!(
            script_working_dir(&resolved_bare).is_some(),
            "normalized bare filename must have a non-empty parent directory"
        );

        let abs_missing = std::env::temp_dir().join("hugur_nonexistent_bridge_server.py");
        let resolved_abs = normalize_script_path(&abs_missing);
        assert_eq!(resolved_abs, abs_missing);
    }

    #[test]
    fn bridge_package_root_resolves_repo_and_flat_slot_layouts() {
        let repo_script = Path::new("/opt/hugur/desktop/bridge_server.py");
        assert_eq!(
            bridge_package_root(repo_script),
            Some(PathBuf::from("/opt/hugur"))
        );

        let flat_slot_script = Path::new("/opt/hugur/releases/1.5.4-beta.10/bridge_server.py");
        assert_eq!(
            bridge_package_root(flat_slot_script),
            Some(PathBuf::from("/opt/hugur/releases/1.5.4-beta.10"))
        );

        let bare_filename = Path::new("bridge_server.py");
        assert_eq!(bridge_package_root(bare_filename), None);

        assert!(
            !BRIDGE_BOOTSTRAP_CODE.contains('{') && !BRIDGE_BOOTSTRAP_CODE.contains('}'),
            "bootstrap snippet must remain a static constant without path interpolation"
        );
    }

    #[cfg(target_os = "linux")]
    fn is_linux_zombie(pid: u32) -> bool {
        let status_path = format!("/proc/{pid}/status");
        match std::fs::read_to_string(status_path) {
            Ok(content) => content
                .lines()
                .any(|line| line.starts_with("State:") && line.contains("Z (zombie)")),
            Err(_) => false,
        }
    }

    fn spawn_long_running_test_child() -> Child {
        #[cfg(unix)]
        {
            Command::new("sleep")
                .arg("60")
                .stdout(std::process::Stdio::null())
                .stderr(std::process::Stdio::null())
                .spawn()
                .expect("spawn sleep child")
        }
        #[cfg(windows)]
        {
            Command::new("ping")
                .args(["-n", "60", "127.0.0.1"])
                .stdout(std::process::Stdio::null())
                .stderr(std::process::Stdio::null())
                .spawn()
                .expect("spawn ping child")
        }
    }

    fn spawn_immediate_exit_test_child() -> Child {
        #[cfg(unix)]
        {
            Command::new("true")
                .stdout(std::process::Stdio::null())
                .stderr(std::process::Stdio::null())
                .spawn()
                .expect("spawn true child")
        }
        #[cfg(windows)]
        {
            Command::new("cmd")
                .args(["/C", "exit", "0"])
                .stdout(std::process::Stdio::null())
                .stderr(std::process::Stdio::null())
                .spawn()
                .expect("spawn cmd exit child")
        }
    }

    #[test]
    fn terminate_bridge_child_kills_and_reaps_running_process() {
        let mut child = spawn_long_running_test_child();
        let pid = child.id();

        terminate_bridge_child(&mut child);

        let status = child
            .try_wait()
            .expect("try_wait after terminate_bridge_child should succeed");
        assert!(
            status.is_some(),
            "killed child process must be reaped with an exit status"
        );
        #[cfg(target_os = "linux")]
        assert!(
            !is_linux_zombie(pid),
            "reaped child pid {pid} must not remain in zombie state"
        );
        let _ = pid;
    }

    struct ChannelReader {
        rx: std::sync::mpsc::Receiver<Vec<u8>>,
        buf: std::io::Cursor<Vec<u8>>,
        eof_tx: Option<std::sync::mpsc::Sender<()>>,
    }

    impl ChannelReader {
        fn new() -> (
            std::sync::mpsc::Sender<Vec<u8>>,
            Self,
            std::sync::mpsc::Receiver<()>,
        ) {
            let (tx, rx) = std::sync::mpsc::channel();
            let (eof_tx, eof_rx) = std::sync::mpsc::channel();
            (
                tx,
                Self {
                    rx,
                    buf: std::io::Cursor::new(Vec::new()),
                    eof_tx: Some(eof_tx),
                },
                eof_rx,
            )
        }
    }

    impl Read for ChannelReader {
        fn read(&mut self, out: &mut [u8]) -> std::io::Result<usize> {
            loop {
                let n = self.buf.read(out)?;
                if n > 0 {
                    return Ok(n);
                }
                match self.rx.recv() {
                    Ok(chunk) => {
                        self.buf = std::io::Cursor::new(chunk);
                    }
                    Err(_) => {
                        if let Some(eof_tx) = self.eof_tx.take() {
                            let _ = eof_tx.send(());
                        }
                        return Ok(0);
                    }
                }
            }
        }
    }

    #[test]
    fn wait_for_bridge_ready_port_returns_port_and_drains_stdout() {
        let (tx, reader, eof_rx) = ChannelReader::new();
        tx.send(b"[boot] starting bridge\nPAI_BRIDGE_READY {\"port\": 9876}\n".to_vec())
            .expect("send ready line");

        let port = wait_for_bridge_ready_port(reader, Duration::from_secs(2));
        assert_eq!(port, Some(9876));

        tx.send(b"[info] subsequent bridge output\n".to_vec())
            .expect("send post-ready output");
        drop(tx);

        assert!(
            eof_rx.recv_timeout(Duration::from_secs(2)).is_ok(),
            "background reader thread must continue draining stdout until EOF"
        );
    }

    #[test]
    fn wait_for_bridge_ready_port_returns_none_on_early_eof() {
        let (tx, reader, eof_rx) = ChannelReader::new();
        tx.send(b"[boot] bridge crashed before ready\n".to_vec())
            .expect("send non-ready line");
        drop(tx);

        let start = std::time::Instant::now();
        let port = wait_for_bridge_ready_port(reader, Duration::from_secs(5));
        assert_eq!(port, None);
        assert!(
            start.elapsed() < Duration::from_secs(2),
            "early EOF should return promptly without waiting for the startup timeout"
        );
        assert!(
            eof_rx.recv_timeout(Duration::from_secs(2)).is_ok(),
            "reader thread should observe EOF and exit"
        );
    }

    #[test]
    fn wait_for_bridge_ready_port_times_out_on_stalled_pipe() {
        let (tx, reader, eof_rx) = ChannelReader::new();

        let start = std::time::Instant::now();
        let port = wait_for_bridge_ready_port(reader, Duration::from_millis(60));
        assert_eq!(port, None);
        assert!(
            start.elapsed() < Duration::from_secs(2),
            "stalled stdout pipe must unblock after timeout"
        );

        // Simulate child termination closing the write end of stdout.
        drop(tx);
        assert!(
            eof_rx.recv_timeout(Duration::from_secs(2)).is_ok(),
            "closing the stalled pipe must allow the background reader thread to exit"
        );
    }

    #[test]
    fn wait_for_bridge_ready_port_times_out_on_mid_line_stall() {
        let (tx, reader, eof_rx) = ChannelReader::new();
        // Send a partial line without a trailing newline and keep the pipe open.
        tx.send(b"PAI_BRIDGE_READY {\"port\": 9876}".to_vec())
            .expect("send partial line");

        let start = std::time::Instant::now();
        let port = wait_for_bridge_ready_port(reader, Duration::from_millis(60));
        assert_eq!(port, None);
        assert!(
            start.elapsed() < Duration::from_secs(2),
            "mid-line stall without newline must still unblock after timeout"
        );

        drop(tx);
        assert!(
            eof_rx.recv_timeout(Duration::from_secs(2)).is_ok(),
            "closing the stalled pipe must allow the background reader thread to exit"
        );
    }

    #[test]
    fn wait_for_bridge_ready_port_handles_verbose_preamble_and_drains_stdout() {
        let (tx, reader, eof_rx) = ChannelReader::new();
        let mut payload = Vec::new();
        for i in 0..45 {
            payload.extend_from_slice(format!("[boot] preamble line {i}\n").as_bytes());
        }
        payload.extend_from_slice(b"PAI_BRIDGE_READY {\"port\": 54321}\n");
        tx.send(payload)
            .expect("send verbose preamble and ready line");

        let port = wait_for_bridge_ready_port(reader, Duration::from_secs(2));
        assert_eq!(port, Some(54321));

        tx.send(b"[info] post-ready output after verbose preamble\n".to_vec())
            .expect("send post-ready output");
        drop(tx);

        assert!(
            eof_rx.recv_timeout(Duration::from_secs(2)).is_ok(),
            "background reader thread must continue draining stdout until EOF"
        );
    }

    #[test]
    fn wait_for_bridge_ready_port_ignores_non_utf8_preamble_lines() {
        let (tx, reader, eof_rx) = ChannelReader::new();
        let mut payload = Vec::new();
        for i in 0..35 {
            payload.extend_from_slice(format!("[boot] preamble line {i} ").as_bytes());
            payload.extend_from_slice(b"\xff\xfe non-utf8\n");
        }
        payload.extend_from_slice(b"PAI_BRIDGE_READY {\"port\": 54322}\n");
        tx.send(payload)
            .expect("send non-utf8 preamble and ready line");

        let port = wait_for_bridge_ready_port(reader, Duration::from_secs(2));
        assert_eq!(port, Some(54322));

        drop(tx);
        assert!(
            eof_rx.recv_timeout(Duration::from_secs(2)).is_ok(),
            "background reader thread must drain stdout until EOF after non-utf8 preamble"
        );
    }

    #[test]
    fn wait_for_bridge_ready_port_times_out_on_continuous_non_ready_output() {
        let (tx, reader, eof_rx) = ChannelReader::new();
        let stop = std::sync::Arc::new(AtomicBool::new(false));
        let stop_producer = std::sync::Arc::clone(&stop);
        let producer = std::thread::spawn(move || {
            let mut i = 0usize;
            while !stop_producer.load(Ordering::Relaxed) {
                if tx
                    .send(format!("[boot] noisy startup line {i}\n").into_bytes())
                    .is_err()
                {
                    break;
                }
                i += 1;
                std::thread::sleep(Duration::from_millis(1));
            }
        });

        let start = Instant::now();
        let port = wait_for_bridge_ready_port(reader, Duration::from_millis(80));
        let elapsed = start.elapsed();

        stop.store(true, Ordering::Relaxed);
        let _ = producer.join();

        assert_eq!(port, None);
        assert!(
            elapsed < Duration::from_secs(2),
            "continuous non-ready stdout output must unblock after timeout"
        );
        assert!(
            eof_rx.recv_timeout(Duration::from_secs(2)).is_ok(),
            "closing the pipe after timeout must allow the background reader thread to exit"
        );
    }

    #[test]
    fn terminate_bridge_child_reaps_already_exited_process() {
        let mut child = spawn_immediate_exit_test_child();
        let pid = child.id();
        std::thread::sleep(Duration::from_millis(50));

        terminate_bridge_child(&mut child);

        let status = child
            .try_wait()
            .expect("try_wait after reaping already-exited child should succeed");
        assert!(
            status.is_some(),
            "already-exited child process must still be reaped"
        );
        #[cfg(target_os = "linux")]
        assert!(
            !is_linux_zombie(pid),
            "already-exited child pid {pid} must not remain in zombie state"
        );
        let _ = pid;
    }

    #[test]
    fn local_appdata_install_roots_from_skips_none_empty_and_whitespace() {
        assert!(local_appdata_install_roots_from(None).is_empty());
        assert!(local_appdata_install_roots_from(Some("")).is_empty());
        assert!(local_appdata_install_roots_from(Some("   ")).is_empty());
        assert!(local_appdata_install_roots_from(Some("\t\r\n ")).is_empty());
    }

    #[test]
    fn local_appdata_install_roots_from_returns_hugur_before_pai() {
        let roots = local_appdata_install_roots_from(Some("/mock/localappdata"));
        assert_eq!(
            roots,
            vec![
                PathBuf::from("/mock/localappdata")
                    .join("Programs")
                    .join("HUGUR"),
                PathBuf::from("/mock/localappdata")
                    .join("Programs")
                    .join("PAI"),
            ]
        );

        let trimmed_roots = local_appdata_install_roots_from(Some("  /mock/localappdata\t "));
        assert_eq!(trimmed_roots, roots);
    }

    fn make_test_app_state(bridge_child: Option<Child>) -> AppState {
        AppState {
            bridge_child: Mutex::new(bridge_child),
            bridge_job: Mutex::new(None),
            close_to_tray: Mutex::new(true),
            bridge_port: Mutex::new(0),
            bridge_token: Mutex::new(String::new()),
            main_revealed: AtomicBool::new(false),
        }
    }

    #[test]
    fn shutdown_bridge_child_kills_reaps_and_clears_stored_child() {
        let child = spawn_long_running_test_child();
        let pid = child.id();
        let state = make_test_app_state(Some(child));

        shutdown_bridge_child(&state);

        assert!(
            state
                .bridge_child
                .lock()
                .expect("lock bridge_child after shutdown")
                .is_none(),
            "shutdown_bridge_child must take and clear the stored child process"
        );
        #[cfg(target_os = "linux")]
        assert!(
            !is_linux_zombie(pid),
            "terminated child pid {pid} must not remain in zombie state"
        );
        let _ = pid;
    }

    #[test]
    fn shutdown_bridge_child_handles_empty_mutex_cleanly() {
        let state = make_test_app_state(None);

        shutdown_bridge_child(&state);

        assert!(
            state
                .bridge_child
                .lock()
                .expect("lock empty bridge_child after shutdown")
                .is_none(),
            "empty bridge_child mutex must remain None after shutdown_bridge_child"
        );
    }

    struct MockRevealableWindow {
        events: Mutex<Vec<String>>,
        fail_ops: bool,
    }

    impl MockRevealableWindow {
        fn new(fail_ops: bool) -> Self {
            Self {
                events: Mutex::new(Vec::new()),
                fail_ops,
            }
        }

        fn record(&self, event: &str) -> tauri::Result<()> {
            self.events
                .lock()
                .expect("lock mock events")
                .push(event.to_string());
            if self.fail_ops {
                Err(tauri::Error::Io(std::io::Error::other(
                    "simulated window op failure",
                )))
            } else {
                Ok(())
            }
        }
    }

    impl RevealableWindow for MockRevealableWindow {
        fn reveal_show(&self) -> tauri::Result<()> {
            self.record("show")
        }

        fn reveal_unminimize(&self) -> tauri::Result<()> {
            self.record("unminimize")
        }

        fn reveal_set_focus(&self) -> tauri::Result<()> {
            self.record("set_focus")
        }

        fn emit_window_shown(&self, source: &str) {
            self.events
                .lock()
                .expect("lock mock events")
                .push(format!("emit_window_shown:{source}"));
        }
    }

    #[test]
    fn reveal_window_executes_show_unminimize_focus_and_emit_in_order() {
        let mock = MockRevealableWindow::new(false);
        reveal_window(&mock, "tray_menu_show");

        let events = mock.events.lock().expect("lock mock events");
        assert_eq!(
            *events,
            vec![
                "show".to_string(),
                "unminimize".to_string(),
                "set_focus".to_string(),
                "emit_window_shown:tray_menu_show".to_string(),
            ]
        );
    }

    #[test]
    fn reveal_window_ignores_window_errors_and_still_emits_shown() {
        let mock = MockRevealableWindow::new(true);
        reveal_window(&mock, "single_instance");

        let events = mock.events.lock().expect("lock mock events");
        assert_eq!(
            *events,
            vec![
                "show".to_string(),
                "unminimize".to_string(),
                "set_focus".to_string(),
                "emit_window_shown:single_instance".to_string(),
            ]
        );
    }

    struct MockControllableWindow {
        events: Mutex<Vec<String>>,
        maximized: Mutex<Result<bool, ()>>,
        fail_ops: bool,
    }

    impl MockControllableWindow {
        fn new(maximized: Result<bool, ()>, fail_ops: bool) -> Self {
            Self {
                events: Mutex::new(Vec::new()),
                maximized: Mutex::new(maximized),
                fail_ops,
            }
        }

        fn record(&self, event: &str) -> tauri::Result<()> {
            self.events
                .lock()
                .expect("lock mock controllable events")
                .push(event.to_string());
            if self.fail_ops {
                Err(tauri::Error::Io(std::io::Error::other(
                    "simulated controllable window op failure",
                )))
            } else {
                Ok(())
            }
        }
    }

    impl RevealableWindow for MockControllableWindow {
        fn reveal_show(&self) -> tauri::Result<()> {
            self.record("show")
        }

        fn reveal_unminimize(&self) -> tauri::Result<()> {
            self.record("unminimize")
        }

        fn reveal_set_focus(&self) -> tauri::Result<()> {
            self.record("set_focus")
        }

        fn emit_window_shown(&self, source: &str) {
            self.events
                .lock()
                .expect("lock mock controllable events")
                .push(format!("emit_window_shown:{source}"));
        }
    }

    impl ControllableWindow for MockControllableWindow {
        fn window_minimize(&self) -> tauri::Result<()> {
            self.record("minimize")
        }

        fn window_is_maximized(&self) -> tauri::Result<bool> {
            self.events
                .lock()
                .expect("lock mock controllable events")
                .push("is_maximized".to_string());
            match *self.maximized.lock().expect("lock maximized state") {
                Ok(val) => Ok(val),
                Err(()) => Err(tauri::Error::Io(std::io::Error::other(
                    "simulated is_maximized failure",
                ))),
            }
        }

        fn window_maximize(&self) -> tauri::Result<()> {
            self.record("maximize")
        }

        fn window_unmaximize(&self) -> tauri::Result<()> {
            self.record("unmaximize")
        }

        fn window_hide(&self) -> tauri::Result<()> {
            self.record("hide")
        }

        fn emit_window_hidden(&self, source: &str) {
            self.events
                .lock()
                .expect("lock mock controllable events")
                .push(format!("emit_window_hidden:{source}"));
        }
    }

    struct MockThemeableWindow {
        applied_dark: Mutex<Vec<bool>>,
    }

    impl MockThemeableWindow {
        fn new() -> Self {
            Self {
                applied_dark: Mutex::new(Vec::new()),
            }
        }
    }

    impl ThemeableWindow for MockThemeableWindow {
        fn apply_theme(&self, dark: bool) {
            self.applied_dark
                .lock()
                .expect("lock theme history")
                .push(dark);
        }
    }

    struct MockProcessExiter {
        exit_codes: Mutex<Vec<i32>>,
    }

    impl MockProcessExiter {
        fn new() -> Self {
            Self {
                exit_codes: Mutex::new(Vec::new()),
            }
        }

        fn codes(&self) -> Vec<i32> {
            self.exit_codes.lock().expect("lock exit codes").clone()
        }
    }

    impl ProcessExiter for MockProcessExiter {
        fn exit_process(&self, code: i32) {
            self.exit_codes.lock().expect("lock exit codes").push(code);
        }
    }

    struct MockJsonEventEmitter {
        emitted: Mutex<Vec<(String, serde_json::Value)>>,
    }

    impl MockJsonEventEmitter {
        fn new() -> Self {
            Self {
                emitted: Mutex::new(Vec::new()),
            }
        }
    }

    impl JsonEventEmitter for MockJsonEventEmitter {
        fn emit(&self, event: &str, payload: serde_json::Value) {
            self.emitted
                .lock()
                .expect("lock emitted events")
                .push((event.to_string(), payload));
        }
    }

    struct MockAppWindowController {
        events: Mutex<Vec<String>>,
    }

    impl MockAppWindowController {
        fn new() -> Self {
            Self {
                events: Mutex::new(Vec::new()),
            }
        }
    }

    impl AppWindowController for MockAppWindowController {
        fn reveal_main(&self, source: &str) {
            self.events
                .lock()
                .expect("lock controller events")
                .push(format!("reveal_main:{source}"));
        }

        fn close_splash(&self) {
            self.events
                .lock()
                .expect("lock controller events")
                .push("close_splash".to_string());
        }
    }

    fn poison_mutex<T: Send + 'static>(mutex: &Mutex<T>) {
        let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let _guard = mutex.lock().expect("acquire mutex to poison");
            panic!("intentional poison for unit test");
        }));
    }

    #[test]
    fn get_bridge_config_core_returns_port_and_token_and_surfaces_lock_errors() {
        let state = make_test_app_state(None);
        *state.bridge_port.lock().expect("lock port") = 9123;
        *state.bridge_token.lock().expect("lock token") = "secret-token".to_string();

        let cfg = get_bridge_config_core(&state).expect("bridge config should succeed");
        assert_eq!(cfg.port, 9123);
        assert_eq!(cfg.token, "secret-token");

        let poisoned_port_state = make_test_app_state(None);
        poison_mutex(&poisoned_port_state.bridge_port);
        assert!(
            get_bridge_config_core(&poisoned_port_state).is_err(),
            "poisoned bridge_port mutex must return Err"
        );

        let poisoned_token_state = make_test_app_state(None);
        poison_mutex(&poisoned_token_state.bridge_token);
        assert!(
            get_bridge_config_core(&poisoned_token_state).is_err(),
            "poisoned bridge_token mutex must return Err"
        );
    }

    #[test]
    fn set_close_behavior_core_updates_state_and_handles_poisoned_mutex() {
        let state = make_test_app_state(None);
        assert!(*state.close_to_tray.lock().expect("lock default"));

        set_close_behavior_core(false, &state);
        assert!(!*state.close_to_tray.lock().expect("lock updated false"));

        set_close_behavior_core(true, &state);
        assert!(*state.close_to_tray.lock().expect("lock updated true"));

        poison_mutex(&state.close_to_tray);
        set_close_behavior_core(false, &state);
    }

    #[test]
    fn set_window_theme_core_forwards_dark_and_light_modes() {
        let mock = MockThemeableWindow::new();
        set_window_theme_core(&mock, true);
        set_window_theme_core(&mock, false);

        assert_eq!(
            *mock.applied_dark.lock().expect("lock applied_dark"),
            vec![true, false]
        );
    }

    #[test]
    fn get_engine_status_core_returns_expected_json_fields_and_surfaces_lock_error() {
        let state = make_test_app_state(None);
        *state.bridge_port.lock().expect("lock port") = 43210;

        let val = get_engine_status_core(&state, "1.5.4-test".to_string())
            .expect("get_engine_status_core should succeed");
        assert_eq!(val["status"], "ready");
        assert_eq!(val["version"], "1.5.4-test");
        assert_eq!(val["framework"], "Tauri 2.0 (Rust)");
        assert_eq!(val["loopback"], "127.0.0.1:43210");

        poison_mutex(&state.bridge_port);
        assert!(
            get_engine_status_core(&state, "1.5.4-test".to_string()).is_err(),
            "poisoned bridge_port mutex must return Err"
        );
    }

    #[test]
    fn app_window_minimize_core_invokes_minimize_and_tolerates_errors() {
        let mock_ok = MockControllableWindow::new(Ok(false), false);
        app_window_minimize_core(&mock_ok);
        assert_eq!(
            *mock_ok.events.lock().expect("lock events"),
            vec!["minimize".to_string()]
        );

        let mock_err = MockControllableWindow::new(Ok(false), true);
        app_window_minimize_core(&mock_err);
        assert_eq!(
            *mock_err.events.lock().expect("lock events"),
            vec!["minimize".to_string()]
        );
    }

    #[test]
    fn app_window_unminimize_core_reveals_window_with_expected_source() {
        let mock = MockControllableWindow::new(Ok(false), false);
        app_window_unminimize_core(&mock);
        assert_eq!(
            *mock.events.lock().expect("lock events"),
            vec![
                "show".to_string(),
                "unminimize".to_string(),
                "set_focus".to_string(),
                "emit_window_shown:app_window_unminimize".to_string(),
            ]
        );
    }

    #[test]
    fn build_bridge_pythonpath_orders_repository_desktop_layout_ahead_of_existing() {
        let repo = PathBuf::from("/workspace/Project-HUGUR");
        let desktop_dir = repo.join("desktop");
        let script = desktop_dir.join("bridge_server.py");
        let existing = std::env::join_paths([
            PathBuf::from("/custom/site-packages"),
            repo.clone(),
            PathBuf::from("/extra/lib"),
        ])
        .expect("join existing paths");

        let built = build_bridge_pythonpath(&script, None, Some(existing.as_os_str()))
            .expect("PYTHONPATH should be built");
        let parts: Vec<PathBuf> = std::env::split_paths(&built).collect();

        assert_eq!(
            parts,
            vec![
                desktop_dir,
                repo,
                PathBuf::from("/custom/site-packages"),
                PathBuf::from("/extra/lib"),
            ]
        );
    }

    #[test]
    fn app_window_toggle_maximize_core_handles_unmaximized_maximized_and_error_states() {
        let not_max = MockControllableWindow::new(Ok(false), false);
        app_window_toggle_maximize_core(&not_max);
        assert_eq!(
            *not_max.events.lock().expect("lock events"),
            vec!["is_maximized".to_string(), "maximize".to_string()]
        );

        let is_max = MockControllableWindow::new(Ok(true), false);
        app_window_toggle_maximize_core(&is_max);
        assert_eq!(
            *is_max.events.lock().expect("lock events"),
            vec!["is_maximized".to_string(), "unmaximize".to_string()]
        );

        let err_max = MockControllableWindow::new(Err(()), false);
        app_window_toggle_maximize_core(&err_max);
        assert_eq!(
            *err_max.events.lock().expect("lock events"),
            vec!["is_maximized".to_string()]
        );
    }

    #[test]
    fn app_window_close_core_hides_to_tray_when_enabled_or_poisoned() {
        let child = spawn_long_running_test_child();
        let state = make_test_app_state(Some(child));
        let window = MockControllableWindow::new(Ok(false), false);
        let exiter = MockProcessExiter::new();

        app_window_close_core(&window, &state, &exiter);

        assert_eq!(
            *window.events.lock().expect("lock events"),
            vec![
                "hide".to_string(),
                "emit_window_hidden:app_window_close".to_string(),
            ]
        );
        assert!(
            exiter.codes().is_empty(),
            "closing to tray must not exit the process"
        );
        assert!(
            state.bridge_child.lock().expect("lock child").is_some(),
            "closing to tray must leave the bridge child running"
        );
        shutdown_bridge_child(&state);

        // Poisoned close_to_tray mutex must default to hiding to tray without exiting.
        let poisoned_state = make_test_app_state(None);
        poison_mutex(&poisoned_state.close_to_tray);
        let window2 = MockControllableWindow::new(Ok(false), false);
        let exiter2 = MockProcessExiter::new();

        app_window_close_core(&window2, &poisoned_state, &exiter2);

        assert_eq!(
            *window2.events.lock().expect("lock events"),
            vec![
                "hide".to_string(),
                "emit_window_hidden:app_window_close".to_string(),
            ]
        );
        assert!(exiter2.codes().is_empty());
    }

    #[test]
    fn app_window_close_core_shuts_down_bridge_and_exits_when_close_to_tray_disabled() {
        let child = spawn_long_running_test_child();
        let pid = child.id();
        let state = make_test_app_state(Some(child));
        *state.close_to_tray.lock().expect("lock close_to_tray") = false;
        let window = MockControllableWindow::new(Ok(false), false);
        let exiter = MockProcessExiter::new();

        app_window_close_core(&window, &state, &exiter);

        assert!(
            window.events.lock().expect("lock events").is_empty(),
            "direct exit branch must not hide the window to tray"
        );
        assert!(
            state.bridge_child.lock().expect("lock child").is_none(),
            "direct exit branch must terminate and clear the bridge child"
        );
        assert_eq!(exiter.codes(), vec![0]);
        #[cfg(target_os = "linux")]
        assert!(
            !is_linux_zombie(pid),
            "bridge child pid {pid} must be reaped before exit"
        );
        let _ = pid;
    }

    #[test]
    fn app_window_exit_core_shuts_down_bridge_and_invokes_exiter_with_zero() {
        let child = spawn_long_running_test_child();
        let pid = child.id();
        let state = make_test_app_state(Some(child));
        let exiter = MockProcessExiter::new();

        app_window_exit_core(&state, &exiter);

        assert!(
            state.bridge_child.lock().expect("lock child").is_none(),
            "app_window_exit_core must terminate and clear the bridge child"
        );
        assert_eq!(exiter.codes(), vec![0]);
        #[cfg(target_os = "linux")]
        assert!(
            !is_linux_zombie(pid),
            "bridge child pid {pid} must be reaped before exit"
        );
        let _ = pid;
    }

    #[test]
    fn set_startup_progress_core_emits_payload_and_clamps_percent_to_100() {
        let emitter = MockJsonEventEmitter::new();
        set_startup_progress_core(&emitter, "booting".to_string(), 42);
        set_startup_progress_core(&emitter, "ready".to_string(), 150);
        set_startup_progress_core(&emitter, "max".to_string(), u8::MAX);

        let emitted = emitter.emitted.lock().expect("lock emitted");
        assert_eq!(emitted.len(), 3);
        assert_eq!(emitted[0].0, "hugur-startup-progress");
        assert_eq!(
            emitted[0].1,
            serde_json::json!({ "stage": "booting", "percent": 42 })
        );
        assert_eq!(emitted[1].0, "hugur-startup-progress");
        assert_eq!(
            emitted[1].1,
            serde_json::json!({ "stage": "ready", "percent": 100 })
        );
        assert_eq!(emitted[2].0, "hugur-startup-progress");
        assert_eq!(
            emitted[2].1,
            serde_json::json!({ "stage": "max", "percent": 100 })
        );
    }

    #[test]
    fn app_window_ready_core_marks_revealed_reveals_main_and_closes_splash() {
        let state = make_test_app_state(None);
        assert!(!state.main_revealed.load(Ordering::SeqCst));
        let controller = MockAppWindowController::new();

        app_window_ready_core(&state, &controller);

        assert!(
            state.main_revealed.load(Ordering::SeqCst),
            "app_window_ready_core must mark main_revealed = true"
        );
        assert_eq!(
            *controller.events.lock().expect("lock controller events"),
            vec![
                "reveal_main:reveal_main_and_close_splash".to_string(),
                "close_splash".to_string(),
            ]
        );
    }

    #[test]
    fn build_bridge_pythonpath_places_flat_release_slot_first_without_parent_leak() {
        let slot = PathBuf::from("/install/HUGUR/releases/1.5.4");
        let script = slot.join("bridge_server.py");
        let existing =
            std::env::join_paths([PathBuf::from("/install/HUGUR")]).expect("join existing paths");

        let built = build_bridge_pythonpath(&script, Some(&slot), Some(existing.as_os_str()))
            .expect("PYTHONPATH should be built");
        let parts: Vec<PathBuf> = std::env::split_paths(&built).collect();

        assert_eq!(parts, vec![slot, PathBuf::from("/install/HUGUR")]);
    }

    #[test]
    fn build_bridge_pythonpath_places_nested_desktop_release_slot_first() {
        let slot = PathBuf::from("/install/HUGUR/releases/1.5.4");
        let script_dir = slot.join("desktop");
        let script = script_dir.join("bridge_server.py");

        let built =
            build_bridge_pythonpath(&script, Some(&slot), None).expect("PYTHONPATH should build");
        let parts: Vec<PathBuf> = std::env::split_paths(&built).collect();

        assert_eq!(parts, vec![slot, script_dir]);
    }
}
