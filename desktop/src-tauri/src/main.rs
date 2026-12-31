// Prevents additional console window on Windows in release
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
#![deny(unsafe_code)]

mod bridge;
mod ipc_commands;
mod platform_win32;
mod release_slots;
mod webview_permissions;

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tauri::menu::{MenuBuilder, MenuItemBuilder};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::Manager;

use bridge::{
    emit_startup_progress, format_tray_status_label, resolve_active_version,
    should_reveal_after_watchdog, shutdown_bridge_child, spawn_background_release_pruner,
    spawn_bridge_daemon, store_bridge_child_or_terminate, AppState, BridgeConfig,
    BridgeLifecycleState, BridgeReadinessGate, BRIDGE_APP_HANDLE,
};
use ipc_commands::{emit_window_hidden, reveal_main_and_close_splash, reveal_main_window};
use platform_win32::apply_native_titlebar_theme;
use webview_permissions::configure_webview_microphone_permissions;

const STARTUP_WATCHDOG_DELAY: Duration = Duration::from_secs(6);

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
            bridge_readiness: Arc::new(BridgeReadinessGate::new()),
            bridge_lifecycle: Mutex::new(BridgeLifecycleState::Starting),
            shutting_down: AtomicBool::new(false),
            tray_status_item: Mutex::new(None),
        })
        .invoke_handler(tauri::generate_handler![
            ipc_commands::get_engine_status,
            ipc_commands::get_bridge_config,
            ipc_commands::set_window_theme,
            ipc_commands::set_startup_progress,
            ipc_commands::app_window_ready,
            ipc_commands::app_window_minimize,
            ipc_commands::app_window_unminimize,
            ipc_commands::app_window_toggle_maximize,
            ipc_commands::app_window_close,
            ipc_commands::set_close_behavior,
            ipc_commands::app_window_exit
        ])
        .setup(|app| {
            if let Some(window) = app.get_webview_window("main") {
                apply_native_titlebar_theme(&window, true);
                configure_webview_microphone_permissions(&window);
            }

            let active_ver = resolve_active_version();
            let status_i = MenuItemBuilder::with_id(
                "status",
                format_tray_status_label(&active_ver, &BridgeLifecycleState::Starting, 0),
            )
            .enabled(false)
            .build(app)?;
            if let Ok(mut tray_lock) = app.state::<AppState>().tray_status_item.lock() {
                *tray_lock = Some(status_i.clone());
            }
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

            // Spawn bridge strictly inside .setup() on a background thread so secondary
            // single-instance launches exit without creating a child process and the splash
            // event loop stays responsive from frame zero.
            let _ = BRIDGE_APP_HANDLE.set(app.handle().clone());
            let boot_handle = app.handle().clone();
            let initial_ver = active_ver.clone();
            let _ = std::thread::Builder::new()
                .name("hugur-bridge-boot".to_string())
                .spawn(move || {
                    let outcome = spawn_bridge_daemon();
                    let state = boot_handle.state::<AppState>();

                    let stored =
                        store_bridge_child_or_terminate(&state, outcome.child, outcome.job);
                    if !stored {
                        state.bridge_readiness.mark_failed_if_booting(BridgeConfig {
                            port: 8765,
                            token: outcome.token,
                        });
                        return;
                    }
                    if let Ok(mut lifecycle) = state.bridge_lifecycle.lock() {
                        if !state.shutting_down.load(Ordering::SeqCst) {
                            *lifecycle = outcome.lifecycle.clone();
                        }
                    }

                    let config = BridgeConfig {
                        port: outcome.port,
                        token: outcome.token,
                    };
                    if let Ok(mut lock) = state.bridge_port.lock() {
                        *lock = if outcome.ready { config.port } else { 0 };
                    }
                    if let Ok(mut lock) = state.bridge_token.lock() {
                        *lock = config.token.clone();
                    }

                    if outcome.ready {
                        state.bridge_readiness.mark_ready(config);
                        emit_startup_progress(&boot_handle, "Local HUGUR bridge ready...", 40);
                        if let Some(root) = outcome.owning_install_root {
                            spawn_background_release_pruner(root);
                        }
                    } else {
                        state.bridge_readiness.mark_failed(config);
                        emit_startup_progress(
                            &boot_handle,
                            "Bridge startup timed out; entering offline recovery...",
                            40,
                        );
                    }

                    let version = if outcome.rolled_back {
                        resolve_active_version()
                    } else {
                        initial_ver
                    };
                    if let Ok(tray_lock) = state.tray_status_item.lock() {
                        if let Some(ref item) = *tray_lock {
                            let _ = item.set_text(format_tray_status_label(
                                &version,
                                &outcome.lifecycle,
                                outcome.port,
                            ));
                        }
                    };
                });

            // Fail-safe startup watchdog: starts counting after bridge startup settles so
            // an automatic rollback never reveals an unconfigured main window prematurely.
            let watchdog_handle = app.handle().clone();
            let _ = std::thread::Builder::new()
                .name("hugur-startup-watchdog".to_string())
                .spawn(move || {
                    let state = watchdog_handle.state::<AppState>();
                    if should_reveal_after_watchdog(
                        &state.bridge_readiness,
                        &state.shutting_down,
                        &state.main_revealed,
                        STARTUP_WATCHDOG_DELAY,
                    ) {
                        reveal_main_and_close_splash(&watchdog_handle);
                    }
                });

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
