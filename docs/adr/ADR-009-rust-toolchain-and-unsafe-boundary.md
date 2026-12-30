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

## Amendment (2026-12-29) — Desktop Win32/WebView2 Boundary (`desktop/src-tauri/src/platform_win32.rs`) and Repo-Wide CI Enforcement

### Context
* `desktop/src-tauri/src/main.rs` previously held five Windows `unsafe` constructs (`BridgeJobObject` `Send` impl, `CloseHandle` drop, Win32 Job Object attachment, WebView2 COM microphone permission callback, and `DwmSetWindowAttribute` titlebar theming) alongside three `extern "system"` blocks without `#![deny(unsafe_code)]` or `// SAFETY:` comments.
* `tools/check_unsafe_isolation.py` previously scanned only `core/build.rs` and `core/src/**/*.rs`, leaving `core/pai_core_ext/` and `desktop/src-tauri/` outside automated isolation enforcement, and Clippy CI jobs did not enable `-D clippy::undocumented_unsafe_blocks`.

### Decision
1. **Authorized desktop Win32 and WebView2 boundary (`desktop/src-tauri/src/platform_win32.rs`):** All Windows `unsafe` constructs and `extern "system"` declarations in the Tauri desktop shell are isolated into `desktop/src-tauri/src/platform_win32.rs` with `#![allow(unsafe_code)]`. `desktop/src-tauri/src/main.rs` enforces `#![deny(unsafe_code)]`.
2. **Exact repository-wide `unsafe` allowlist:** Across the entire repository, `unsafe` code is permitted exclusively in three non-symlink files:
   * `core/src/win32.rs` (Win32 telemetry and process hardening)
   * `core/pai_core_ext/src/lib.rs` (in-process C-ABI native extension FFI boundary)
   * `desktop/src-tauri/src/platform_win32.rs` (desktop Win32 Job Object, WebView2 COM, and DWM titlebar boundary)
3. **Automated repo-wide CI & Clippy gates:** `tools/check_unsafe_isolation.py` audits `core/build.rs`, `core/src/**/*.rs`, `core/pai_core_ext/**/*.rs`, and `desktop/src-tauri/**/*.rs` (excluding `target/` directories) in `windows-ci.yml`, `desktop-ci.yml`, and `release.yml`. Every `unsafe` block across all crates must carry an explicit `// SAFETY:` comment enforced via `-D clippy::undocumented_unsafe_blocks`.


