//! Desktop Win32 & WebView2 Platform Boundary (ADR-009)
//!
//! Isolates all Windows-specific `unsafe` FFI and COM interop for `hugur-desktop`:
//! - Win32 Job Object lifecycle (`CreateJobObjectW`, `SetInformationJobObject`,
//!   `AssignProcessToJobObject`, `CloseHandle`) to ensure the Python bridge daemon
//!   terminates when the desktop host exits.
//! - WebView2 COM microphone permission filtering (`PermissionRequestedEventHandler`).
//! - Desktop Window Manager (DWM) native titlebar theming (`DwmSetWindowAttribute`).
//!
//! # Safety Invariant Policy (ADR-009)
//! This is the ONLY file in `desktop/src-tauri` permitted to contain `unsafe` code.
//! Every `unsafe` block and `unsafe impl` must state its safety justification in a
//! `// SAFETY:` comment.

#![allow(unsafe_code)]

use std::process::Child;

#[cfg(windows)]
use std::os::windows::io::AsRawHandle;

#[cfg(windows)]
pub(crate) struct BridgeJobObject(*mut std::ffi::c_void);

#[cfg(windows)]
// SAFETY: A Win32 Job Object kernel handle is an opaque OS handle that is not
// bound to the creating thread and may be closed from any thread when
// `BridgeJobObject` is dropped.
unsafe impl Send for BridgeJobObject {}

#[cfg(windows)]
impl Drop for BridgeJobObject {
    fn drop(&mut self) {
        #[link(name = "kernel32")]
        extern "system" {
            fn CloseHandle(h_object: *mut std::ffi::c_void) -> i32;
        }
        if !self.0.is_null() {
            // SAFETY: `self.0` is a non-null, exclusively owned Win32 Job Object
            // handle returned by `CreateJobObjectW`, and is immediately cleared
            // to null so it is never closed more than once.
            unsafe {
                let _ = CloseHandle(self.0);
            }
            self.0 = std::ptr::null_mut();
        }
    }
}

#[cfg(not(windows))]
pub(crate) struct BridgeJobObject;

#[cfg(windows)]
pub(crate) fn attach_child_to_kill_on_close_job(child: &Child) -> Option<BridgeJobObject> {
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
    const JOB_OBJECT_LIMIT_BREAKAWAY_OK: u32 = 0x0000_0800;
    const JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: u32 = 0x0000_2000;

    // SAFETY: `CreateJobObjectW` accepts null attributes and name to create an
    // anonymous Job Object; `JobObjectExtendedLimitInformation` is a `#[repr(C)]`
    // plain-old-data struct valid when zero-initialized and passed by pointer with
    // its exact byte length to `SetInformationJobObject`; `child.as_raw_handle()`
    // yields a valid process handle for the live `Child`; on any failure path
    // `CloseHandle` releases `job` exactly once before returning `None`.
    unsafe {
        let job = CreateJobObjectW(std::ptr::null_mut(), std::ptr::null());
        if job.is_null() {
            return None;
        }
        let mut info: JobObjectExtendedLimitInformation = std::mem::zeroed();
        info.basic_limit_information.limit_flags =
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK;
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
pub(crate) fn attach_child_to_kill_on_close_job(_child: &Child) -> Option<BridgeJobObject> {
    None
}

#[cfg(windows)]
pub(crate) fn configure_webview_microphone_permissions(window: &tauri::WebviewWindow) {
    use webview2_com::Microsoft::Web::WebView2::Win32::{
        COREWEBVIEW2_PERMISSION_KIND, COREWEBVIEW2_PERMISSION_KIND_MICROPHONE,
        COREWEBVIEW2_PERMISSION_STATE_ALLOW, COREWEBVIEW2_PERMISSION_STATE_DENY,
    };
    use webview2_com::{take_pwstr, PermissionRequestedEventHandler};

    let _ = window.with_webview(|platform_webview| {
        // SAFETY: `with_webview` invokes this closure on the UI thread with a
        // live WebView2 controller. COM calls (`CoreWebView2`, `PermissionKind`,
        // `Uri`, `SetState`, `add_PermissionRequested`) receive valid stack
        // out-pointers and owned COM interface references, and `take_pwstr`
        // frees the CoTaskMem-allocated URI string returned by `args.Uri`.
        unsafe {
            let Ok(core_webview) = platform_webview.controller().CoreWebView2() else {
                return;
            };
            let handler = PermissionRequestedEventHandler::create(Box::new(|_, args| {
                let Some(args) = args else {
                    return Ok(());
                };
                let mut kind = COREWEBVIEW2_PERMISSION_KIND::default();
                if args.PermissionKind(&mut kind).is_ok()
                    && kind == COREWEBVIEW2_PERMISSION_KIND_MICROPHONE
                {
                    let mut uri_ptr = webview2_com::pwstr_from_str("");
                    let uri = if args.Uri(&mut uri_ptr).is_ok() {
                        take_pwstr(uri_ptr)
                    } else {
                        String::new()
                    };
                    let state = if crate::is_allowed_local_media_origin(&uri) {
                        COREWEBVIEW2_PERMISSION_STATE_ALLOW
                    } else {
                        COREWEBVIEW2_PERMISSION_STATE_DENY
                    };
                    let _ = args.SetState(state);
                }
                Ok(())
            }));
            let mut token = 0i64;
            let _ = core_webview.add_PermissionRequested(&handler, &mut token);
        }
    });
}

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

        // SAFETY: `raw_hwnd` is a valid HWND obtained from the live Tauri
        // `WebviewWindow`, and each `DwmSetWindowAttribute` call receives a
        // properly aligned pointer to a stack scalar together with its exact
        // byte size (`size_of::<i32>()` or `size_of::<u32>()`).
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
