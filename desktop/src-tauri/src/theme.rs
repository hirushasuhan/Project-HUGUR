#[cfg(windows)]
pub(crate) fn apply_native_titlebar_theme(window: &tauri::WebviewWindow, dark: bool) {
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
pub(crate) fn apply_native_titlebar_theme(_window: &tauri::WebviewWindow, _dark: bool) {}
