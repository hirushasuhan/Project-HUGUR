//! Win32 Native FFI Boundary for HUGUR Studio Desktop Shell
//!
//! Provides isolated Windows FFI calls:
//! - `BCryptGenRandom` for CSPRNG bridge token generation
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

/// Fills `buf` with cryptographically secure random bytes using Windows `BCryptGenRandom`.
/// Returns `true` on success, or `false` if unavailable or if the OS call fails.
#[cfg(windows)]
pub fn fill_random_bytes(buf: &mut [u8]) -> bool {
    #[link(name = "bcrypt")]
    extern "system" {
        fn BCryptGenRandom(
            h_algorithm: *mut std::ffi::c_void,
            pb_buffer: *mut u8,
            cb_buffer: u32,
            dw_flags: u32,
        ) -> i32;
    }

    if buf.is_empty() {
        return true;
    }
    let Ok(len) = u32::try_from(buf.len()) else {
        return false;
    };

    // SAFETY: `buf.as_mut_ptr()` points to a valid writable buffer of `len` bytes, and
    // `BCRYPT_USE_SYSTEM_PREFERRED_RNG` (0x00000002) permits a null algorithm handle.
    let status = unsafe {
        BCryptGenRandom(
            std::ptr::null_mut(),
            buf.as_mut_ptr(),
            len,
            0x0000_0002, // BCRYPT_USE_SYSTEM_PREFERRED_RNG
        )
    };
    status == 0
}

#[cfg(not(windows))]
pub fn fill_random_bytes(_buf: &mut [u8]) -> bool {
    false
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
        let raw_hwnd = hwnd.0 as *mut std::ffi::c_void;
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

    #[test]
    fn fill_random_bytes_behaves_per_platform() {
        let mut buf = [0u8; 32];
        let ok = fill_random_bytes(&mut buf);
        #[cfg(windows)]
        {
            assert!(ok);
            assert!(buf.iter().any(|&b| b != 0));
        }
        #[cfg(not(windows))]
        {
            assert!(!ok);
        }
    }
}
