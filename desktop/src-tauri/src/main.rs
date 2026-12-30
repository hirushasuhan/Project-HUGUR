// Prevents additional console window on Windows in release
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
#![deny(unsafe_code)]

mod bridge;
mod ipc_commands;
mod platform_win32;
mod release_slots;
mod webview_permissions;

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::Duration;
use tauri::menu::{MenuBuilder, MenuItemBuilder};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::Manager;

use bridge::{resolve_active_version, shutdown_bridge_child, spawn_bridge_daemon, AppState};
use ipc_commands::{emit_window_hidden, reveal_main_and_close_splash, reveal_main_window};
use platform_win32::apply_native_titlebar_theme;
use webview_permissions::configure_webview_microphone_permissions;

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
    tauri::Builder::default()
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
        .run(tauri::generate_context!())
        .expect("error while running HUGUR Studio Tauri application");
}
