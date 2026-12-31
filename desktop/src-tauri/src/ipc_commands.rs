use std::sync::atomic::Ordering;
use std::sync::Arc;
use tauri::{Emitter, Manager};

use crate::bridge::{
    resolve_active_version, shutdown_bridge_child, AppState, BridgeConfig, BridgeLifecycleState,
    BridgeReadinessGate,
};
use crate::platform_win32::apply_native_titlebar_theme;

const EVENT_WINDOW_HIDDEN: &str = "hugur://window-hidden";
const EVENT_WINDOW_SHOWN: &str = "hugur://window-shown";

#[cfg(test)]
fn is_valid_tauri_event_name(name: &str) -> bool {
    !name.is_empty()
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'/' | b':' | b'_'))
}

pub(crate) fn emit_window_hidden<E: Emitter<tauri::Wry>>(target: &E, source: &str) {
    let _ = target.emit(
        EVENT_WINDOW_HIDDEN,
        serde_json::json!({
            "visible": false,
            "source": source,
        }),
    );
}

pub(crate) fn emit_window_shown<E: Emitter<tauri::Wry>>(target: &E, source: &str) {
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

pub(crate) fn reveal_main_window(app: &tauri::AppHandle, source: &str) {
    if let Some(window) = app.get_webview_window("main") {
        reveal_window(&window, source);
    }
}

#[cfg(test)]
fn get_bridge_config_core(state: &AppState) -> Result<BridgeConfig, String> {
    let port = *state.bridge_port.lock().map_err(|e| e.to_string())?;
    let token = state
        .bridge_token
        .lock()
        .map_err(|e| e.to_string())?
        .clone();
    Ok(BridgeConfig { port, token })
}

async fn wait_for_bridge_config(gate: Arc<BridgeReadinessGate>) -> Result<BridgeConfig, String> {
    tauri::async_runtime::spawn_blocking(move || gate.wait_settled())
        .await
        .map_err(|err| format!("Failed waiting for bridge startup: {err}"))?
}

#[tauri::command]
pub(crate) async fn get_bridge_config(app: tauri::AppHandle) -> Result<BridgeConfig, String> {
    let gate = Arc::clone(&app.state::<AppState>().bridge_readiness);
    wait_for_bridge_config(gate).await
}

fn set_close_behavior_core(to_tray: bool, state: &AppState) {
    if let Ok(mut lock) = state.close_to_tray.lock() {
        *lock = to_tray;
    }
}

#[tauri::command]
pub(crate) fn set_close_behavior(to_tray: bool, state: tauri::State<AppState>) {
    set_close_behavior_core(to_tray, &state);
}

fn set_window_theme_core<W: ThemeableWindow>(window: &W, dark: bool) {
    window.apply_theme(dark);
}

#[tauri::command]
pub(crate) fn set_window_theme(window: tauri::WebviewWindow, dark: bool) {
    set_window_theme_core(&window, dark);
}

fn get_engine_status_core(state: &AppState, ver: String) -> Result<serde_json::Value, String> {
    let mut child_lock = state.bridge_child.lock().map_err(|e| e.to_string())?;
    let mut port_lock = state.bridge_port.lock().map_err(|e| e.to_string())?;
    let mut lifecycle = state.bridge_lifecycle.lock().map_err(|e| e.to_string())?;
    let mut running = false;
    if let Some(child) = child_lock.as_mut() {
        match child.try_wait() {
            Ok(None) => running = true,
            Ok(Some(status)) => {
                *child_lock = None;
                *port_lock = 0;
                *lifecycle =
                    BridgeLifecycleState::Failed(format!("Bridge process exited ({status})"));
            }
            Err(err) => {
                *lifecycle = BridgeLifecycleState::Failed(format!(
                    "Failed to query bridge process status: {err}"
                ))
            }
        }
    }
    let port = *port_lock;
    if running && port > 0 && matches!(*lifecycle, BridgeLifecycleState::Running) {
        return Ok(
            serde_json::json!({"status":"ready","version":ver,"framework":"Tauri 2.0 (Rust)","loopback":format!("127.0.0.1:{}",port)}),
        );
    }
    let reason = match &*lifecycle {
        BridgeLifecycleState::Failed(msg) => msg.clone(),
        BridgeLifecycleState::Starting => "Bridge process is starting".to_string(),
        BridgeLifecycleState::Running if !running => "Bridge process is not running".to_string(),
        BridgeLifecycleState::Running => "Bridge port is not bound".to_string(),
    };
    Ok(
        serde_json::json!({"status":"error","version":ver,"framework":"Tauri 2.0 (Rust)","loopback":serde_json::Value::Null,"error":reason}),
    )
}

#[tauri::command]
pub(crate) fn get_engine_status(
    state: tauri::State<AppState>,
) -> Result<serde_json::Value, String> {
    get_engine_status_core(&state, resolve_active_version())
}

fn app_window_minimize_core<W: ControllableWindow>(window: &W) {
    let _ = window.window_minimize();
}

#[tauri::command]
pub(crate) fn app_window_minimize(window: tauri::Window) {
    app_window_minimize_core(&window);
}

fn app_window_unminimize_core<W: RevealableWindow>(window: &W) {
    reveal_window(window, "app_window_unminimize");
}

#[tauri::command]
pub(crate) fn app_window_unminimize(window: tauri::Window) {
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
pub(crate) fn app_window_toggle_maximize(window: tauri::Window) {
    app_window_toggle_maximize_core(&window);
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
pub(crate) fn app_window_close(window: tauri::Window, state: tauri::State<AppState>) {
    app_window_close_core(&window, &state, &StdProcessExiter);
}

fn app_window_exit_core<P: ProcessExiter>(state: &AppState, exiter: &P) {
    shutdown_bridge_child(state);
    exiter.exit_process(0);
}

#[tauri::command]
pub(crate) fn app_window_exit(state: tauri::State<AppState>) {
    app_window_exit_core(&state, &StdProcessExiter);
}

fn reveal_main_and_close_splash_core<C: AppWindowController>(state: &AppState, controller: &C) {
    state.main_revealed.store(true, Ordering::SeqCst);
    controller.reveal_main("reveal_main_and_close_splash");
    controller.close_splash();
}

pub(crate) fn reveal_main_and_close_splash(app: &tauri::AppHandle) {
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
pub(crate) fn set_startup_progress(app: tauri::AppHandle, stage: String, percent: u8) {
    set_startup_progress_core(&app, stage, percent);
}

fn app_window_ready_core<C: AppWindowController>(state: &AppState, controller: &C) {
    reveal_main_and_close_splash_core(state, controller);
}

#[tauri::command]
pub(crate) fn app_window_ready(app: tauri::AppHandle) {
    let state = app.state::<AppState>();
    app_window_ready_core(&state, &app);
}

#[cfg(test)]
mod tests {
    use super::*;
    #[cfg(target_os = "linux")]
    use crate::bridge::tests::is_linux_zombie;
    use crate::bridge::tests::{
        make_test_app_state, spawn_immediate_exit_test_child, spawn_long_running_test_child,
    };
    use std::sync::Mutex;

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
    fn wait_for_bridge_config_async_resolves_after_background_boot_without_blocking_setup() {
        use std::time::Duration;

        let gate = Arc::new(BridgeReadinessGate::new());
        let boot_gate = Arc::clone(&gate);
        let token = crate::bridge::generate_token().expect("generate token");
        let expected_token = token.clone();

        // Simulate .setup() spawning background boot work (120ms) and returning immediately (< 50ms)
        let setup_start = std::time::Instant::now();
        let boot_thread = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(120));
            boot_gate.mark_ready(BridgeConfig { port: 51234, token });
        });
        assert!(
            setup_start.elapsed() < Duration::from_millis(50),
            "spawning background boot thread must return in under 50ms"
        );

        let resolved = tauri::async_runtime::block_on(wait_for_bridge_config(Arc::clone(&gate)))
            .expect("async wait_for_bridge_config should resolve once ready");
        boot_thread.join().expect("join boot thread");

        assert_eq!(resolved.port, 51234);
        assert_eq!(resolved.token, expected_token);
        assert_eq!(resolved.token.len(), 64);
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
        let state = make_test_app_state(Some(spawn_long_running_test_child()));
        *state.bridge_port.lock().expect("lock port") = 43210;
        *state.bridge_lifecycle.lock().expect("lock lifecycle") = BridgeLifecycleState::Running;

        let val = get_engine_status_core(&state, "1.5.4-test".to_string())
            .expect("get_engine_status_core should succeed");
        assert_eq!(val["status"], "ready");
        assert_eq!(val["version"], "1.5.4-test");
        assert_eq!(val["framework"], "Tauri 2.0 (Rust)");
        assert_eq!(val["loopback"], "127.0.0.1:43210");
        shutdown_bridge_child(&state);

        poison_mutex(&state.bridge_port);
        assert!(
            get_engine_status_core(&state, "1.5.4-test".to_string()).is_err(),
            "poisoned bridge_port mutex must return Err"
        );
    }

    #[test]
    fn get_engine_status_rejects_stale_port_after_child_exit() {
        let mut child = spawn_immediate_exit_test_child();
        child.wait().expect("wait for test child");
        let state = make_test_app_state(Some(child));
        *state.bridge_port.lock().expect("lock port") = 43210;
        *state.bridge_lifecycle.lock().expect("lock lifecycle") = BridgeLifecycleState::Running;

        let status = get_engine_status_core(&state, "test".into()).expect("query engine status");

        assert_eq!(status["status"], "error");
        assert!(status["loopback"].is_null());
        assert_eq!(*state.bridge_port.lock().expect("lock port"), 0);
        assert!(state.bridge_child.lock().expect("lock child").is_none());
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
}
