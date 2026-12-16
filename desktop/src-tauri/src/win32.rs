//! Win32 Native FFI Boundary for HUGUR Studio Desktop Shell
//!
//! Provides isolated Windows FFI calls:
//! - `DwmSetWindowAttribute` for native Win32 dark/light titlebar theming
//! - Win32 Job Objects (`CreateJobObjectW`, `SetInformationJobObject`,
//!   `AssignProcessToJobObject`, `CloseHandle`) to terminate the supervised
//!   bridge child process automatically when the desktop shell exits
//!
//! # Safety Invariant Policy (ADR-009)
//! This is the ONLY file in `desktop/src-tauri/src/` permitted to contain `unsafe` code.
//! Every `unsafe` block must state its safety justification in a `// SAFETY:` comment.

#![allow(unsafe_code)]

use std::process::Child;

#[cfg(windows)]
use std::os::windows::io::AsRawHandle;

#[cfg(windows)]
pub struct BridgeJobObject(*mut std::ffi::c_void);

#[cfg(windows)]
// SAFETY: A Win32 Job Object HANDLE is a kernel handle that is not bound to a specific OS thread
// and can safely be sent across threads and closed from another thread on Drop.
unsafe impl Send for BridgeJobObject {}

#[cfg(windows)]
impl Drop for BridgeJobObject {
    fn drop(&mut self) {
        #[link(name = "kernel32")]
        extern "system" {
            fn CloseHandle(h_object: *mut std::ffi::c_void) -> i32;
        }
        if !self.0.is_null() {
            // SAFETY: `self.0` is a valid, non-null Win32 Job Object handle owned exclusively
            // by this `BridgeJobObject` instance and is nulled immediately after closing.
            unsafe {
                let _ = CloseHandle(self.0);
            }
            self.0 = std::ptr::null_mut();
        }
    }
}

#[cfg(not(windows))]
pub struct BridgeJobObject;

/// Attaches `child` to a Win32 Job Object configured with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`
/// so the OS automatically terminates the bridge child if the Tauri host exits abruptly.
#[cfg(windows)]
pub fn attach_child_to_kill_on_close_job(child: &Child) -> Option<BridgeJobObject> {
    #[repr(C)]
    struct JobObjectBasicLimitInformation {
        per_process_user_time_limit: i64,
        per_job_user_time_limit: i64,
        limit_flags: u32,
        minimum_working_set_size: usize,
        maximum_working_set_size: usize,
        active_process_limit: u32,
        affinity: usize,
        priority_class: u32,
        scheduling_class: u32,
    }

    #[repr(C)]
    struct IoCounters {
        read_operation_count: u64,
        write_operation_count: u64,
        other_operation_count: u64,
        read_transfer_count: u64,
        write_transfer_count: u64,
        other_transfer_count: u64,
    }

    #[repr(C)]
    struct JobObjectExtendedLimitInformation {
        basic_limit_information: JobObjectBasicLimitInformation,
        io_info: IoCounters,
        process_memory_limit: usize,
        job_memory_limit: usize,
        peak_process_memory_used: usize,
        peak_job_memory_used: usize,
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn CreateJobObjectW(
            lp_job_attributes: *mut std::ffi::c_void,
            lp_name: *const u16,
        ) -> *mut std::ffi::c_void;
        fn SetInformationJobObject(
            h_job: *mut std::ffi::c_void,
            job_object_information_class: u32,
            lp_job_object_information: *const std::ffi::c_void,
            cb_job_object_information_length: u32,
        ) -> i32;
        fn AssignProcessToJobObject(
            h_job: *mut std::ffi::c_void,
            h_process: *mut std::ffi::c_void,
        ) -> i32;
        fn CloseHandle(h_object: *mut std::ffi::c_void) -> i32;
    }

    const JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS: u32 = 9;
    const JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: u32 = 0x0000_2000;

    // SAFETY: `CreateJobObjectW` returns either null or a valid job handle; `info` is a POD
    // `#[repr(C)]` struct matching Win32's `JOBOBJECT_EXTENDED_LIMIT_INFORMATION` layout;
    // `child.as_raw_handle()` is a valid process handle for the live `Child`; and `job` is
    // closed immediately on any error path.
    unsafe {
        let job = CreateJobObjectW(std::ptr::null_mut(), std::ptr::null());
        if job.is_null() {
            return None;
        }
        let mut info: JobObjectExtendedLimitInformation = std::mem::zeroed();
        info.basic_limit_information.limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        let ok_info = SetInformationJobObject(
            job,
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
            std::ptr::from_ref(&info).cast::<std::ffi::c_void>(),
            std::mem::size_of::<JobObjectExtendedLimitInformation>() as u32,
        );
        if ok_info == 0 {
            let _ = CloseHandle(job);
            return None;
        }
        let proc_handle = child.as_raw_handle();
        let ok_assign = AssignProcessToJobObject(job, proc_handle);
        if ok_assign == 0 {
            let _ = CloseHandle(job);
            return None;
        }
        Some(BridgeJobObject(job))
    }
}

#[cfg(not(windows))]
pub fn attach_child_to_kill_on_close_job(_child: &Child) -> Option<BridgeJobObject> {
    None
}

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
