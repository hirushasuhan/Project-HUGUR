//! Win32 Native FFI Boundary for HUGUR Studio Desktop Shell
//!
//! Provides isolated Windows FFI calls:
//! - `DwmSetWindowAttribute` for native Win32 dark/light titlebar theming
//!
//! # Safety Invariant Policy (ADR-009)
//! This is the ONLY file in `desktop/src-tauri/src/` permitted to contain `unsafe` code.
//! Every `unsafe` block must state its safety justification in a `// SAFETY:` comment.

#![allow(unsafe_code)]

/// Returns `(dark_flag, border_color, caption_color, text_color)` in Win32 COLORREF (`0x00BBGGRR`)
/// format for the requested theme mode.
#[cfg_attr(not(windows), allow(dead_code))]
pub fn titlebar_colors_for_theme(dark: bool) -> (i32, u32, u32, u32) {
    if dark {
        (1, 0x0022_2222, 0x0000_0000, 0x00FF_FFFF)
    } else {
        (0, 0x00E5_E5E5, 0x00FF_FFFF, 0x0000_0000)
    }
}

/// Applies native Windows 11 DWM titlebar colors and dark mode attributes to `window`.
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
        let (dark_val, border_color, caption_color, text_color) = titlebar_colors_for_theme(dark);

        // SAFETY: `raw_hwnd` is a valid HWND obtained from Tauri's live WebviewWindow, and each
        // attribute pointer references a properly aligned stack value matching `cb_attribute`.
        unsafe {
            let _ = DwmSetWindowAttribute(
                raw_hwnd,
                20, // DWMWA_USE_IMMERSIVE_DARK_MODE
                (&dark_val as *const i32).cast::<std::ffi::c_void>(),
                std::mem::size_of::<i32>() as u32,
            );
            let _ = DwmSetWindowAttribute(
                raw_hwnd,
                34, // DWMWA_BORDER_COLOR
                (&border_color as *const u32).cast::<std::ffi::c_void>(),
                std::mem::size_of::<u32>() as u32,
            );
            let _ = DwmSetWindowAttribute(
                raw_hwnd,
                35, // DWMWA_CAPTION_COLOR
                (&caption_color as *const u32).cast::<std::ffi::c_void>(),
                std::mem::size_of::<u32>() as u32,
            );
            let _ = DwmSetWindowAttribute(
                raw_hwnd,
                36, // DWMWA_TEXT_COLOR
                (&text_color as *const u32).cast::<std::ffi::c_void>(),
                std::mem::size_of::<u32>() as u32,
            );
        }
    }
}

#[cfg(not(windows))]
pub fn apply_native_titlebar_theme(_window: &tauri::WebviewWindow, _dark: bool) {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn titlebar_colors_match_dark_and_light_modes() {
        assert_eq!(
            titlebar_colors_for_theme(true),
            (1, 0x0022_2222, 0x0000_0000, 0x00FF_FFFF)
        );
        assert_eq!(
            titlebar_colors_for_theme(false),
            (0, 0x00E5_E5E5, 0x00FF_FFFF, 0x0000_0000)
        );
    }
}
