//! Win32 Native FFI Helpers for HUGUR Studio Desktop Shell
//!
//! Isolates all `unsafe` Win32 FFI calls (`DwmSetWindowAttribute`,
//! Win32 Job Objects `CreateJobObjectW`/`SetInformationJobObject`/`AssignProcessToJobObject`)
//! into a single auditable module, mirroring `core/src/win32.rs` (ADR-009).
//!
//! # Safety Invariant Policy
//! This is the ONLY file in `desktop/src-tauri/src/` permitted to contain `unsafe` code.
//! Every `unsafe` block must document its invariants in a `// SAFETY:` comment.

#![allow(unsafe_code)]

use std::process::Child;

#[cfg(windows)]
use std::os::windows::io::AsRawHandle;

#[cfg(windows)]
pub struct BridgeJobObject(*mut std::ffi::c_void);

// SAFETY: A Win32 Job Object handle (`HANDLE`) is an opaque kernel object handle that can be
// safely owned and closed from another thread when guarded by `Mutex`.
#[cfg(windows)]
unsafe impl Send for BridgeJobObject {}

#[cfg(windows)]
impl Drop for BridgeJobObject {
    fn drop(&mut self) {
        #[link(name = "kernel32")]
        extern "system" {
            fn CloseHandle(h_object: *mut std::ffi::c_void) -> i32;
        }
        if !self.0.is_null() {
            // SAFETY: `self.0` is a valid non-null Win32 Job Object handle owned exclusively by
            // this `BridgeJobObject` and nulled immediately after closing.
            unsafe {
                let _ = CloseHandle(self.0);
            }
            self.0 = std::ptr::null_mut();
        }
    }
}

#[cfg(not(windows))]
pub struct BridgeJobObject;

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

    // SAFETY: `CreateJobObjectW` accepts null attributes/name; `info` is a POD `#[repr(C)]`
    // struct zero-initialized with its exact `size_of` byte length; `child.as_raw_handle()`
    // returns a valid live process handle for the duration of this call; on any error the
    // created job handle is closed before returning `None`.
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
            &info as *const _ as *const std::ffi::c_void,
            std::mem::size_of::<JobObjectExtendedLimitInformation>() as u32,
        );
        if ok_info == 0 {
            let _ = CloseHandle(job);
            return None;
        }
        let proc_handle = child.as_raw_handle() as *mut std::ffi::c_void;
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
