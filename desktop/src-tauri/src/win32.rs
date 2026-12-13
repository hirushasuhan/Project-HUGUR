//! Win32 Native FFI Helpers for HUGUR Studio Desktop Shell
//!
//! Isolates all `unsafe` Win32 FFI calls (`DwmSetWindowAttribute`)
//! into a single auditable module, mirroring `core/src/win32.rs` (ADR-009).
//!
//! # Safety Invariant Policy
//! This is the ONLY file in `desktop/src-tauri/src/` permitted to contain `unsafe` code.
//! Every `unsafe` block must document its invariants in a `// SAFETY:` comment.

#![allow(unsafe_code)]

/// Applies the HUGUR monochrome dark/light theme to the native Windows 11 title bar
/// via `DwmSetWindowAttribute`.
#[cfg(windows)]
pub fn apply_native_titlebar_theme(window: &tauri::WebviewWindow, dark: bool) {
    #[link(name = "dwmapi")]
    extern "system" {
        fn DwmSetWindowAttribute(
            hwnd: *mut std::ffi::c_void,
            dw_attribute: u32,
            pv_attribute: *const std::ffi::c_void,
            cb_attribute: u32,
        ) -> i32;
    }

    if let Ok(hwnd) = window.hwnd() {
        let raw_hwnd = hwnd.0;
        let dark_val: i32 = if dark { 1 } else { 0 };
        let caption_color: u32 = if dark { 0x0000_0000 } else { 0x00FF_FFFF };
        let text_color: u32 = if dark { 0x00FF_FFFF } else { 0x0000_0000 };
        let border_color: u32 = if dark { 0x0022_2222 } else { 0x00E5_E5E5 };

        // SAFETY: `raw_hwnd` is a valid Win32 HWND owned by the live `WebviewWindow`, and each
        // attribute pointer references a stack-allocated scalar with its exact `size_of` byte length.
        unsafe {
            let _ = DwmSetWindowAttribute(
                raw_hwnd,
                20, // DWMWA_USE_IMMERSIVE_DARK_MODE
                &dark_val as *const i32 as *const std::ffi::c_void,
                std::mem::size_of::<i32>() as u32,
            );
            let _ = DwmSetWindowAttribute(
                raw_hwnd,
                34, // DWMWA_BORDER_COLOR
                &border_color as *const u32 as *const std::ffi::c_void,
                std::mem::size_of::<u32>() as u32,
            );
            let _ = DwmSetWindowAttribute(
                raw_hwnd,
                35, // DWMWA_CAPTION_COLOR
                &caption_color as *const u32 as *const std::ffi::c_void,
                std::mem::size_of::<u32>() as u32,
            );
            let _ = DwmSetWindowAttribute(
                raw_hwnd,
                36, // DWMWA_TEXT_COLOR
                &text_color as *const u32 as *const std::ffi::c_void,
                std::mem::size_of::<u32>() as u32,
            );
        }
    }
}

#[cfg(not(windows))]
pub fn apply_native_titlebar_theme(_window: &tauri::WebviewWindow, _dark: bool) {}
