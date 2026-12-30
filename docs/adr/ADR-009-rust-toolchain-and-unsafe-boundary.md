# ADR-009 — Rust toolchain targets and the `unsafe` boundary (slice VS3)

**Status:** Accepted (confirmed by owner, 2026-10-07) · **Date:** 2026-10-07
**Relates to:** ADR-004 (language scope and vertical slices)

## Context
* VS2 (pure tier and URL policies) is finished with `unsafe = 0` and only `serde`/`serde_json` as dependencies.
* VS3 replaces the Python telemetry readers with native Win32 calls (`GlobalMemoryStatusEx`, `GetSystemTimes`, `GetSystemPowerStatus`). FFI requires `unsafe`.
* The owner's development machine uses `stable-x86_64-pc-windows-gnu` (WinLibs GCC linker); CI (`windows-latest`) uses `x86_64-pc-windows-msvc`.

## Decision
1. **`unsafe` boundary:** `unsafe` is allowed only in `core/src/win32.rs` (and later one dedicated memory-protection module for `VirtualLock`/`zeroize`). Every `unsafe` block carries a `// SAFETY:` comment stating the invariant it relies on. All other modules keep `#![forbid(unsafe_code)]`-style enforcement (`#![deny(unsafe_code)]` at crate level with a single scoped `#[allow]` in `win32.rs`), and CI greps that no other file contains `unsafe`.
2. **Win32 bindings:** use the `windows-sys` crate (no runtime, thin bindings), version pinned through `Cargo.lock`. Add `cargo audit` (or `cargo deny`) to CI before release builds.
3. **Parity, not just policy:** the 200 tier vectors already prove the *policy*. A separate **telemetry parity check** compares the Rust readers with the Python readers on the same machine: available RAM within ±5 %, memory-load percentage within ±3 points, identical tier when both are given the same input numbers.
4. **Toolchains:** CI (MSVC) is the reference build for releases. The local GNU toolchain is accepted for development. A CI job also builds and tests the GNU target so divergence is detected early. Any behavioural difference between targets is a bug in the code, not an accepted variance.
5. **No fake values:** if a Win32 call fails the field is `null` (the tier policy then falls back to BALANCED with the reason `memory-telemetry-unavailable`), exactly as in the Python implementation.

## Consequences
* A small, auditable `unsafe` surface; reviewers read one file for memory-safety obligations.
* Slightly more CI time (two targets plus the audit step).

## If reversed
Call the Python reader through IPC and keep the Rust crate free of `unsafe` code (slower, adds a process boundary and an extra trust edge).

---

## Amendment (2026-12-13) — In-Process Native Extension FFI Boundary (`core/pai_core_ext`)

### Context
* Calling `hugur-core --bridge` via `subprocess.run` per policy primitive (`is_secret_file`, `sanitize_header`, `scan_secret_content`, etc.) incurs OS process spawn and JSON IPC overhead (~3 ms/call).
* Adding PyO3 or CPython-version-coupled bindings would introduce a large proc-macro dependency tree and require per-Python-version artifacts across MSVC, GNU, and Linux builds.

### Decision
1. **Isolated FFI crate (`core/pai_core_ext`):** A separate workspace member `cdylib` crate at `core/pai_core_ext/src/lib.rs` is authorized as a dedicated C-ABI FFI boundary alongside `core/src/win32.rs`.
2. **Core library invariant preserved:** `core/src/` continues to enforce `#![deny(unsafe_code)]` everywhere outside `core/src/win32.rs`; the CI grep check over `core/src/` remains unchanged and green.
3. **Zero new external dependencies:** `core/pai_core_ext/Cargo.toml` depends exclusively on `pai-core` (path dependency) and `serde_json` (already pinned in `core/Cargo.lock`), avoiding Python ABI coupling or new third-party crates.
4. **FFI safety rules:** Every `unsafe` block in `core/pai_core_ext/src/lib.rs` carries a `// SAFETY:` comment stating pointer/slice/lifetime invariants; every `extern "C"` entrypoint wraps execution in `std::panic::catch_unwind` so Rust panics never unwind across FFI; heap buffers transfer ownership via `Box<[u8]>` and are released via `pai_ext_free_buffer`.
5. **Kill-switch & fallback:** Setting `HUGUR_DISABLE_NATIVE_EXT=1` (or `PAI_DISABLE_NATIVE_EXT=1`) disables in-process loading and restores `--bridge` subprocess process isolation.

---

## Amendment (2026-12-29) — Desktop Win32 & WebView2 Boundary (`desktop/src-tauri/src/platform_win32.rs`)

### Context
* `desktop/src-tauri/src/main.rs` performs Windows-specific Job Object lifecycle management (`CreateJobObjectW`, `SetInformationJobObject`, `AssignProcessToJobObject`, `CloseHandle`), WebView2 COM microphone permission filtering (`PermissionRequestedEventHandler`), and DWM titlebar theming (`DwmSetWindowAttribute`).
* Previously, those `unsafe` blocks and `extern "system"` declarations lived directly in `desktop/src-tauri/src/main.rs` without `#![deny(unsafe_code)]`, `// SAFETY:` comments, or coverage by `tools/check_unsafe_isolation.py`.

### Decision
1. **Isolated desktop platform module (`desktop/src-tauri/src/platform_win32.rs`):** All Windows `unsafe` constructs and `extern "system"` blocks in `desktop/src-tauri` are isolated into `desktop/src-tauri/src/platform_win32.rs` with `#![allow(unsafe_code)]`. `desktop/src-tauri/src/main.rs` enforces `#![deny(unsafe_code)]`.
2. **Authorized repo-wide `unsafe` allowlist:** Across the entire repository (`core`, `core/pai_core_ext`, and `desktop/src-tauri`), `unsafe` code is permitted **only** in the following three exact non-symlink files:
   * `core/src/win32.rs`
   * `core/pai_core_ext/src/lib.rs`
   * `desktop/src-tauri/src/platform_win32.rs`
3. **Automated CI & Clippy enforcement:** `tools/check_unsafe_isolation.py` audits `core/build.rs`, `core/src/**/*.rs`, `core/pai_core_ext/**/*.rs`, and `desktop/src-tauri/**/*.rs` (excluding `target/`), and CI workflows (`windows-ci.yml`, `desktop-ci.yml`, and `release.yml`) enforce both `tools/check_unsafe_isolation.py` and `-D clippy::undocumented_unsafe_blocks` so every `unsafe` block carries an explicit `// SAFETY:` comment.


