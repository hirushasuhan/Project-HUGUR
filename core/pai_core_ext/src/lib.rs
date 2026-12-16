//! HUGUR AI (PAI) - In-Process Native Extension FFI Boundary (`pai_core_ext`).
//!
//! Exposes `pai-core` policy primitives and the full `bridge` dispatcher over a minimal,
//! Python-version-independent C-ABI (`cdylib`) with zero additional external crate dependencies.
//!
//! Safety invariants (per ADR-009 Amendment):
//! - All `unsafe` FFI glue is strictly confined to this crate (`core/src/` remains `#![deny(unsafe_code)]`
//!   outside `core/src/win32.rs`).
//! - Every `extern "C"` entrypoint wraps execution in `std::panic::catch_unwind` so Rust panics
//!   never unwind across the FFI boundary.
//! - Every `unsafe` block documents its pointer/slice/lifetime invariant with a `// SAFETY:` comment.
//! - Returned heap buffers are owned as `Box<[u8]>` and MUST be released via `pai_ext_free_buffer`.

use std::panic::{catch_unwind, AssertUnwindSafe};
use std::ptr;
use std::slice;

use pai_core::bridge::{handle_raw_bridge_request, BridgeResponse, MAX_REQUEST_BYTES};
use pai_core::ed25519;
use pai_core::ingest::{
    defang_envelope_markers, is_junk_dir, is_secret_file, sanitize_header,
    sanitize_terminal_output, sanitize_text_content, scan_secret_content, wrap_untrusted_envelope,
};

/// Status codes returned by `pai_ext_*` C-ABI functions.
pub const EXT_OK: i32 = 0;
pub const EXT_TRUE: i32 = 1;
pub const EXT_FALSE: i32 = 0;
pub const EXT_ERR_INVALID_ARG: i32 = -1;
pub const EXT_ERR_INVALID_PARAM: i32 = -2;
pub const EXT_ERR_TOO_LARGE: i32 = -3;
pub const EXT_ERR_PANIC: i32 = -4;

/// Converts a raw `(ptr, len)` UTF-8 buffer into a `&str`.
/// Allows `ptr == null` only when `len == 0` (represented as `""`).
///
/// # Safety
/// Caller must ensure that if `len > 0`, `ptr` is non-null and valid for reads of `len` bytes
/// for the duration of `'a`.
unsafe fn read_utf8_slice<'a>(ptr: *const u8, len: usize) -> Result<&'a str, i32> {
    if len == 0 {
        return Ok("");
    }
    if ptr.is_null() {
        return Err(EXT_ERR_INVALID_ARG);
    }
    // SAFETY: Caller guarantees `ptr` is valid for `len` bytes when `len > 0`.
    let bytes = unsafe { slice::from_raw_parts(ptr, len) };
    std::str::from_utf8(bytes).map_err(|_| EXT_ERR_INVALID_ARG)
}

/// Converts an optional raw `(ptr, len)` UTF-8 buffer into `Option<&str>`.
/// `ptr == null` represents `None`; non-null with `len == 0` represents `Some("")`.
///
/// # Safety
/// Caller must ensure that if `ptr` is non-null and `len > 0`, `ptr` is valid for reads
/// of `len` bytes for the duration of `'a`.
unsafe fn read_opt_utf8_slice<'a>(ptr: *const u8, len: usize) -> Result<Option<&'a str>, i32> {
    if ptr.is_null() {
        return Ok(None);
    }
    if len == 0 {
        return Ok(Some(""));
    }
    // SAFETY: Caller guarantees `ptr` is valid for `len` bytes when non-null and `len > 0`.
    let bytes = unsafe { slice::from_raw_parts(ptr, len) };
    std::str::from_utf8(bytes)
        .map(Some)
        .map_err(|_| EXT_ERR_INVALID_ARG)
}

/// Transfers ownership of a `Vec<u8>` as a `Box<[u8]>` to the caller via `(out_ptr, out_len)`.
/// For empty buffers, writes `(null, 0)` so callers do not need to call `pai_ext_free_buffer`.
///
/// # Safety
/// Caller must guarantee `out_ptr` and `out_len` are non-null, aligned, writable pointers.
unsafe fn write_out_bytes(data: Vec<u8>, out_ptr: *mut *mut u8, out_len: *mut usize) -> i32 {
    if out_ptr.is_null() || out_len.is_null() {
        return EXT_ERR_INVALID_ARG;
    }
    if data.is_empty() {
        // SAFETY: `out_ptr` and `out_len` were checked non-null above and caller guarantees validity.
        unsafe {
            *out_ptr = ptr::null_mut();
            *out_len = 0;
        }
        return EXT_OK;
    }
    let boxed: Box<[u8]> = data.into_boxed_slice();
    let len = boxed.len();
    let raw_slice: *mut [u8] = Box::into_raw(boxed);
    let raw_ptr: *mut u8 = raw_slice as *mut u8;
    // SAFETY: `out_ptr` and `out_len` were checked non-null above and caller guarantees validity.
    unsafe {
        *out_ptr = raw_ptr;
        *out_len = len;
    }
    EXT_OK
}

/// Frees a byte buffer previously returned by a `pai_ext_*` function.
///
/// # Safety
/// `ptr` and `len` must match a buffer previously allocated by `write_out_bytes` in this library
/// and must not be freed more than once. Passing a null pointer is a safe no-op.
#[no_mangle]
pub unsafe extern "C" fn pai_ext_free_buffer(ptr: *mut u8, len: usize) {
    if ptr.is_null() || len == 0 {
        return;
    }
    let _ = catch_unwind(AssertUnwindSafe(|| {
        // SAFETY: `ptr` and `len` originate from `Box::into_raw(Box<[u8]>)` in `write_out_bytes`.
        unsafe {
            let slice_ptr = ptr::slice_from_raw_parts_mut(ptr, len);
            let _ = Box::from_raw(slice_ptr);
        }
    }));
}

/// Fast-path in-process `is_secret_file(path) -> bool`.
/// Returns `1` (true), `0` (false), or negative error code.
///
/// # Safety
/// If `path_len > 0`, `path_ptr` must be valid for reads of `path_len` bytes.
#[no_mangle]
pub unsafe extern "C" fn pai_ext_is_secret_file(path_ptr: *const u8, path_len: usize) -> i32 {
    catch_unwind(AssertUnwindSafe(|| {
        // SAFETY: Caller upholds slice validity for `(path_ptr, path_len)`.
        let path = match unsafe { read_utf8_slice(path_ptr, path_len) } {
            Ok(s) => s,
            Err(code) => return code,
        };
        if is_secret_file(path) {
            EXT_TRUE
        } else {
            EXT_FALSE
        }
    }))
    .unwrap_or(EXT_ERR_PANIC)
}

/// Fast-path in-process `is_junk_dir(dirname) -> bool`.
/// Returns `1` (true), `0` (false), or negative error code.
///
/// # Safety
/// If `dir_len > 0`, `dir_ptr` must be valid for reads of `dir_len` bytes.
#[no_mangle]
pub unsafe extern "C" fn pai_ext_is_junk_dir(dir_ptr: *const u8, dir_len: usize) -> i32 {
    catch_unwind(AssertUnwindSafe(|| {
        // SAFETY: Caller upholds slice validity for `(dir_ptr, dir_len)`.
        let dirname = match unsafe { read_utf8_slice(dir_ptr, dir_len) } {
            Ok(s) => s,
            Err(code) => return code,
        };
        if is_junk_dir(dirname) {
            EXT_TRUE
        } else {
            EXT_FALSE
        }
    }))
    .unwrap_or(EXT_ERR_PANIC)
}

/// Fast-path in-process `scan_secret_content(text, file_path)`.
/// Returns `1` if a secret match string was written to `(out_ptr, out_len)`, `0` if None,
/// or negative error code.
///
/// # Safety
/// Caller must ensure input slices and writable output pointers are valid.
#[no_mangle]
pub unsafe extern "C" fn pai_ext_scan_secret_content(
    text_ptr: *const u8,
    text_len: usize,
    file_path_ptr: *const u8,
    file_path_len: usize,
    out_ptr: *mut *mut u8,
    out_len: *mut usize,
) -> i32 {
    catch_unwind(AssertUnwindSafe(|| {
        if out_ptr.is_null() || out_len.is_null() {
            return EXT_ERR_INVALID_ARG;
        }
        // SAFETY: Caller upholds slice validity for input buffers.
        let text = match unsafe { read_utf8_slice(text_ptr, text_len) } {
            Ok(s) => s,
            Err(code) => return code,
        };
        // SAFETY: Caller upholds optional slice validity for `(file_path_ptr, file_path_len)`.
        let file_path = match unsafe { read_opt_utf8_slice(file_path_ptr, file_path_len) } {
            Ok(s) => s,
            Err(code) => return code,
        };
        match scan_secret_content(text, file_path) {
            Some(secret_type) => {
                // SAFETY: `out_ptr` and `out_len` are non-null and writable per caller contract.
                let rc = unsafe {
                    write_out_bytes(secret_type.to_string().into_bytes(), out_ptr, out_len)
                };
                if rc == EXT_OK {
                    EXT_TRUE
                } else {
                    rc
                }
            }
            None => {
                // SAFETY: `out_ptr` and `out_len` were checked non-null above.
                unsafe {
                    *out_ptr = ptr::null_mut();
                    *out_len = 0;
                }
                EXT_FALSE
            }
        }
    }))
    .unwrap_or(EXT_ERR_PANIC)
}

/// Fast-path in-process `sanitize_header(header)`.
///
/// # Safety
/// Caller must ensure input slice and writable output pointers are valid.
#[no_mangle]
pub unsafe extern "C" fn pai_ext_sanitize_header(
    header_ptr: *const u8,
    header_len: usize,
    out_ptr: *mut *mut u8,
    out_len: *mut usize,
) -> i32 {
    catch_unwind(AssertUnwindSafe(|| {
        // SAFETY: Caller upholds slice validity for `(header_ptr, header_len)`.
        let header = match unsafe { read_utf8_slice(header_ptr, header_len) } {
            Ok(s) => s,
            Err(code) => return code,
        };
        let sanitized = sanitize_header(header);
        // SAFETY: Caller guarantees `out_ptr` and `out_len` are valid writable pointers.
        unsafe { write_out_bytes(sanitized.into_bytes(), out_ptr, out_len) }
    }))
    .unwrap_or(EXT_ERR_PANIC)
}

/// Fast-path in-process `sanitize_terminal_output(text)`.
///
/// # Safety
/// Caller must ensure input slice and writable output pointers are valid.
#[no_mangle]
pub unsafe extern "C" fn pai_ext_sanitize_terminal_output(
    text_ptr: *const u8,
    text_len: usize,
    out_ptr: *mut *mut u8,
    out_len: *mut usize,
) -> i32 {
    catch_unwind(AssertUnwindSafe(|| {
        // SAFETY: Caller upholds slice validity for `(text_ptr, text_len)`.
        let text = match unsafe { read_utf8_slice(text_ptr, text_len) } {
            Ok(s) => s,
            Err(code) => return code,
        };
        let sanitized = sanitize_terminal_output(text);
        // SAFETY: Caller guarantees `out_ptr` and `out_len` are valid writable pointers.
        unsafe { write_out_bytes(sanitized.into_bytes(), out_ptr, out_len) }
    }))
    .unwrap_or(EXT_ERR_PANIC)
}

/// Fast-path in-process `sanitize_text_content(text, max_line_length)`.
/// Returns `EXT_ERR_INVALID_PARAM` (-2) when `max_line_length == 0 || max_line_length > 1_000_000`.
///
/// # Safety
/// Caller must ensure input slice and writable output pointers are valid.
#[no_mangle]
pub unsafe extern "C" fn pai_ext_sanitize_text_content(
    text_ptr: *const u8,
    text_len: usize,
    max_line_length: usize,
    out_ptr: *mut *mut u8,
    out_len: *mut usize,
) -> i32 {
    catch_unwind(AssertUnwindSafe(|| {
        if max_line_length == 0 || max_line_length > 1_000_000 {
            return EXT_ERR_INVALID_PARAM;
        }
        // SAFETY: Caller upholds slice validity for `(text_ptr, text_len)`.
        let text = match unsafe { read_utf8_slice(text_ptr, text_len) } {
            Ok(s) => s,
            Err(code) => return code,
        };
        let sanitized = sanitize_text_content(text, max_line_length);
        // SAFETY: Caller guarantees `out_ptr` and `out_len` are valid writable pointers.
        unsafe { write_out_bytes(sanitized.into_bytes(), out_ptr, out_len) }
    }))
    .unwrap_or(EXT_ERR_PANIC)
}

/// Fast-path in-process `defang_envelope_markers(text, nonce)`.
///
/// # Safety
/// Caller must ensure input slices and writable output pointers are valid.
#[no_mangle]
pub unsafe extern "C" fn pai_ext_defang_envelope_markers(
    text_ptr: *const u8,
    text_len: usize,
    nonce_ptr: *const u8,
    nonce_len: usize,
    out_ptr: *mut *mut u8,
    out_len: *mut usize,
) -> i32 {
    catch_unwind(AssertUnwindSafe(|| {
        // SAFETY: Caller upholds slice validity for `(text_ptr, text_len)`.
        let text = match unsafe { read_utf8_slice(text_ptr, text_len) } {
            Ok(s) => s,
            Err(code) => return code,
        };
        // SAFETY: Caller upholds optional slice validity for `(nonce_ptr, nonce_len)`.
        let nonce = match unsafe { read_opt_utf8_slice(nonce_ptr, nonce_len) } {
            Ok(s) => s,
            Err(code) => return code,
        };
        let result = defang_envelope_markers(text, nonce);
        // SAFETY: Caller guarantees `out_ptr` and `out_len` are valid writable pointers.
        unsafe { write_out_bytes(result.into_bytes(), out_ptr, out_len) }
    }))
    .unwrap_or(EXT_ERR_PANIC)
}

/// Fast-path in-process `wrap_untrusted_envelope(content, header, nonce)`.
///
/// # Safety
/// Caller must ensure input slices and writable output pointers are valid.
#[no_mangle]
pub unsafe extern "C" fn pai_ext_wrap_untrusted_envelope(
    content_ptr: *const u8,
    content_len: usize,
    header_ptr: *const u8,
    header_len: usize,
    nonce_ptr: *const u8,
    nonce_len: usize,
    out_ptr: *mut *mut u8,
    out_len: *mut usize,
) -> i32 {
    catch_unwind(AssertUnwindSafe(|| {
        // SAFETY: Caller upholds slice validity for input buffers.
        let content = match unsafe { read_utf8_slice(content_ptr, content_len) } {
            Ok(s) => s,
            Err(code) => return code,
        };
        // SAFETY: Caller upholds optional slice validity for `(header_ptr, header_len)`.
        let header = match unsafe { read_opt_utf8_slice(header_ptr, header_len) } {
            Ok(s) => s,
            Err(code) => return code,
        };
        // SAFETY: Caller upholds slice validity for `(nonce_ptr, nonce_len)`.
        let nonce = match unsafe { read_utf8_slice(nonce_ptr, nonce_len) } {
            Ok(s) => s,
            Err(code) => return code,
        };
        let wrapped = wrap_untrusted_envelope(content, header, nonce);
        // SAFETY: Caller guarantees `out_ptr` and `out_len` are valid writable pointers.
        unsafe { write_out_bytes(wrapped.into_bytes(), out_ptr, out_len) }
    }))
    .unwrap_or(EXT_ERR_PANIC)
}

/// Fast-path in-process `verify_ed25519(pk_bytes, msg_bytes, sig_bytes)`.
/// Accepts raw bytes (`pk_len == 32`, `sig_len == 64`). Returns `1` (valid), `0` (invalid),
/// or negative error code on null pointers.
///
/// # Safety
/// Caller must ensure each non-empty slice pointer is valid for its length.
#[no_mangle]
pub unsafe extern "C" fn pai_ext_verify_ed25519(
    pk_ptr: *const u8,
    pk_len: usize,
    msg_ptr: *const u8,
    msg_len: usize,
    sig_ptr: *const u8,
    sig_len: usize,
) -> i32 {
    catch_unwind(AssertUnwindSafe(|| {
        if pk_len != 32 || sig_len != 64 {
            return EXT_FALSE;
        }
        if pk_ptr.is_null() || sig_ptr.is_null() || (msg_len > 0 && msg_ptr.is_null()) {
            return EXT_ERR_INVALID_ARG;
        }
        // SAFETY: `pk_ptr` and `sig_ptr` are non-null and validated to lengths 32 and 64.
        let pk_slice = unsafe { slice::from_raw_parts(pk_ptr, 32) };
        // SAFETY: `sig_ptr` is non-null and validated to length 64.
        let sig_slice = unsafe { slice::from_raw_parts(sig_ptr, 64) };
        let msg_slice = if msg_len == 0 {
            &[]
        } else {
            // SAFETY: `msg_ptr` is non-null when `msg_len > 0` and caller guarantees validity.
            unsafe { slice::from_raw_parts(msg_ptr, msg_len) }
        };
        let mut pk = [0u8; 32];
        pk.copy_from_slice(pk_slice);
        let mut sig = [0u8; 64];
        sig.copy_from_slice(sig_slice);
        if ed25519::verify(&pk, msg_slice, &sig) {
            EXT_TRUE
        } else {
            EXT_FALSE
        }
    }))
    .unwrap_or(EXT_ERR_PANIC)
}

/// Full in-process JSON bridge dispatcher covering all 18 `BridgeRequest` operations
/// (`handshake`, `get_ingest_limits`, `is_secret_file`, `is_junk_dir`, `scan_secret_content`,
/// `sanitize_terminal_output`, `sanitize_text_content`, `sanitize_header`,
/// `defang_envelope_markers`, `wrap_untrusted_envelope`, `decode_envelope_json`,
/// `decode_value`, `verify_verdict_frame`, `extract_example_assertions`, `verify_ed25519`,
/// `verify_release`, `ingest_file`, `ingest_folder`) with zero OS subprocess creation.
///
/// # Safety
/// Caller must ensure `(req_ptr, req_len)` is a valid readable slice and `(out_ptr, out_len)`
/// are valid writable pointers.
#[no_mangle]
pub unsafe extern "C" fn pai_ext_bridge_call_json(
    req_ptr: *const u8,
    req_len: usize,
    out_ptr: *mut *mut u8,
    out_len: *mut usize,
) -> i32 {
    catch_unwind(AssertUnwindSafe(|| {
        if out_ptr.is_null() || out_len.is_null() {
            return EXT_ERR_INVALID_ARG;
        }
        if req_len > MAX_REQUEST_BYTES {
            let resp = BridgeResponse::err(
                "Request input exceeds maximum limit of 16 MiB",
                "RequestTooLarge",
            );
            let serialized = serde_json::to_vec(&resp).unwrap_or_default();
            // SAFETY: `out_ptr` and `out_len` were checked non-null above.
            let _ = unsafe { write_out_bytes(serialized, out_ptr, out_len) };
            return EXT_ERR_TOO_LARGE;
        }
        // SAFETY: Caller upholds slice validity for `(req_ptr, req_len)`.
        let req_str = match unsafe { read_utf8_slice(req_ptr, req_len) } {
            Ok(s) => s.trim(),
            Err(_) => {
                let resp =
                    BridgeResponse::err("Request input is not valid UTF-8", "InvalidEncoding");
                let serialized = serde_json::to_vec(&resp).unwrap_or_default();
                // SAFETY: `out_ptr` and `out_len` were checked non-null above.
                let _ = unsafe { write_out_bytes(serialized, out_ptr, out_len) };
                return EXT_ERR_INVALID_ARG;
            }
        };
        let resp = handle_raw_bridge_request(req_str);
        let serialized = match serde_json::to_vec(&resp) {
            Ok(v) => v,
            Err(e) => {
                let fallback = BridgeResponse::err(
                    format!("Serialization error: {}", e),
                    "SerializationError",
                );
                serde_json::to_vec(&fallback).unwrap_or_default()
            }
        };
        // SAFETY: `out_ptr` and `out_len` were checked non-null above.
        unsafe { write_out_bytes(serialized, out_ptr, out_len) }
    }))
    .unwrap_or(EXT_ERR_PANIC)
}

#[cfg(test)]
mod tests {
    use super::*;

    unsafe fn take_utf8(ptr: *mut u8, len: usize) -> String {
        if ptr.is_null() || len == 0 {
            return String::new();
        }
        // SAFETY: `ptr` and `len` come from `write_out_bytes` in the test.
        let bytes = unsafe { slice::from_raw_parts(ptr, len) }.to_vec();
        // SAFETY: Freeing once immediately after copying into `Vec<u8>`.
        unsafe { pai_ext_free_buffer(ptr, len) };
        String::from_utf8(bytes).expect("valid utf8")
    }

    #[test]
    fn test_fast_path_primitives() {
        let env_path = b".env";
        let main_path = b"main.py";
        // SAFETY: Static byte slices are valid for their lengths.
        unsafe {
            assert_eq!(
                pai_ext_is_secret_file(env_path.as_ptr(), env_path.len()),
                EXT_TRUE
            );
            assert_eq!(
                pai_ext_is_secret_file(main_path.as_ptr(), main_path.len()),
                EXT_FALSE
            );
            assert_eq!(pai_ext_is_secret_file(ptr::null(), 5), EXT_ERR_INVALID_ARG);
            assert_eq!(pai_ext_is_secret_file(ptr::null(), 0), EXT_FALSE);

            let junk = b"node_modules";
            let src = b"src";
            assert_eq!(pai_ext_is_junk_dir(junk.as_ptr(), junk.len()), EXT_TRUE);
            assert_eq!(pai_ext_is_junk_dir(src.as_ptr(), src.len()), EXT_FALSE);
        }
    }

    #[test]
    fn test_sanitize_and_scan_fast_paths() {
        let mut out_ptr: *mut u8 = ptr::null_mut();
        let mut out_len: usize = 0;

        let header = b"file.py\n\r\x1b[31m";
        // SAFETY: Local variables and byte slices are valid.
        unsafe {
            assert_eq!(
                pai_ext_sanitize_header(header.as_ptr(), header.len(), &mut out_ptr, &mut out_len),
                EXT_OK
            );
            let sanitized = take_utf8(out_ptr, out_len);
            assert!(!sanitized.contains('\n'));
            assert!(!sanitized.contains('\x1b'));
        }

        let clean = b"hello world";
        // SAFETY: Local variables and byte slices are valid.
        unsafe {
            assert_eq!(
                pai_ext_scan_secret_content(
                    clean.as_ptr(),
                    clean.len(),
                    ptr::null(),
                    0,
                    &mut out_ptr,
                    &mut out_len
                ),
                EXT_FALSE
            );
            assert!(out_ptr.is_null());
            assert_eq!(out_len, 0);
        }

        // Dynamic test token construction per AGENTS.md secret hygiene rule
        let mut secret_text = String::from("sk-proj-");
        secret_text.push_str("abcdefghijklmnopqrstuvwxyz1234567890");
        // SAFETY: Local variables and string buffer are valid.
        unsafe {
            assert_eq!(
                pai_ext_scan_secret_content(
                    secret_text.as_ptr(),
                    secret_text.len(),
                    ptr::null(),
                    0,
                    &mut out_ptr,
                    &mut out_len
                ),
                EXT_TRUE
            );
            let hit = take_utf8(out_ptr, out_len);
            assert!(!hit.is_empty());
        }
    }

    #[test]
    fn test_bridge_call_json_handshake_and_strict_errors() {
        let mut out_ptr: *mut u8 = ptr::null_mut();
        let mut out_len: usize = 0;
        let req = br#"{"op":"handshake"}"#;
        // SAFETY: Valid input slice and output pointers.
        unsafe {
            assert_eq!(
                pai_ext_bridge_call_json(req.as_ptr(), req.len(), &mut out_ptr, &mut out_len),
                EXT_OK
            );
            let resp_str = take_utf8(out_ptr, out_len);
            let v: serde_json::Value = serde_json::from_str(&resp_str).unwrap();
            assert_eq!(v["status"], "ok");
            assert_eq!(v["result"]["protocol_version"], 1);
            assert_eq!(v["result"]["conformance_vector_count"], 92);
        }

        let bad_req = br#"{"op":"is_secret_file","path":".env","extra":1}"#;
        // SAFETY: Valid input slice and output pointers.
        unsafe {
            assert_eq!(
                pai_ext_bridge_call_json(
                    bad_req.as_ptr(),
                    bad_req.len(),
                    &mut out_ptr,
                    &mut out_len
                ),
                EXT_OK
            );
            let resp_str = take_utf8(out_ptr, out_len);
            let v: serde_json::Value = serde_json::from_str(&resp_str).unwrap();
            assert_eq!(v["status"], "error");
            assert_eq!(v["error_type"], "InvalidRequest");
        }
    }
}
