//! Win32 Native FFI Helpers for HUGUR Studio Desktop Shell
//!
//! Isolates all `unsafe` Win32 FFI calls (`BCryptGenRandom` and `DwmSetWindowAttribute`)
//! into a single auditable module, mirroring `core/src/win32.rs` (ADR-009).
//!
//! # Safety Invariant Policy
//! This is the ONLY file in `desktop/src-tauri/src/` permitted to contain `unsafe` code.
//! Every `unsafe` block must document its invariants in a `// SAFETY:` comment.

#![allow(unsafe_code)]

/// Fills `buf` with cryptographically strong random bytes using Windows CNG `BCryptGenRandom`.
/// Returns `true` on success, or `false` on non-Windows platforms or OS error.
#[cfg(windows)]
pub fn generate_random_bytes(buf: &mut [u8]) -> bool {
    if buf.is_empty() {
        return true;
    }

    #[link(name = "bcrypt")]
    extern "system" {
        fn BCryptGenRandom(
            h_algorithm: *mut std::ffi::c_void,
            pb_buffer: *mut u8,
            cb_buffer: u32,
            dw_flags: u32,
        ) -> i32;
    }

    let Ok(len) = u32::try_from(buf.len()) else {
        return false;
    };

    // SAFETY: `buf.as_mut_ptr()` is valid for writes of `len` bytes, and passing a null
    // algorithm handle with `BCRYPT_USE_SYSTEM_PREFERRED_RNG` (0x00000002) is documented
    // by Microsoft CNG to use the system-preferred CSPRNG without opening an algorithm handle.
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
pub fn generate_random_bytes(_buf: &mut [u8]) -> bool {
    false
}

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
        let raw_hwnd = hwnd.0 as *mut std::ffi::c_void;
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_generate_random_bytes_behavior() {
        let mut buf = [0u8; 32];
        let ok = generate_random_bytes(&mut buf);
        #[cfg(windows)]
        {
            assert!(ok, "BCryptGenRandom should succeed on Windows");
            assert!(
                buf.iter().any(|&b| b != 0),
                "CSPRNG output should not be all zeros"
            );
        }
        #[cfg(not(windows))]
        {
            assert!(!ok);
        }
    }
}
