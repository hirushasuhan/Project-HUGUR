//! Isolated Win32 Native Hardware Telemetry FFI Crate (ADR-009)
//!
//! Provides direct OS queries using Win32 API functions:
//! - `GlobalMemoryStatusEx` for physical and virtual memory
//! - `GetSystemTimes` for CPU utilization
//! - `GetSystemPowerStatus` for battery and AC line status
//!
//! # Safety Invariant Policy (ADR-004 & ADR-009)
//! This crate is the ONLY crate in `core/` permitted to contain `unsafe` code.
//! Every `unsafe` block must state its safety justification in a `// SAFETY:` comment.

/// Raw battery telemetry fields read from Win32 `GetSystemPowerStatus`.
#[derive(Debug, Clone, PartialEq)]
pub struct RawBatteryInfo {
    pub percent: Option<f64>,
    pub on_ac: Option<bool>,
}

#[cfg(windows)]
mod imp {
    use std::mem::size_of;
    use std::thread::sleep;
    use std::time::Duration;
    use windows_sys::Win32::Foundation::FILETIME;
    use windows_sys::Win32::System::Console::SetConsoleCtrlHandler;
    use windows_sys::Win32::System::LibraryLoader::{
        SetDefaultDllDirectories, LOAD_LIBRARY_SEARCH_SYSTEM32,
    };
    use windows_sys::Win32::System::Power::{GetSystemPowerStatus, SYSTEM_POWER_STATUS};
    use windows_sys::Win32::System::SystemInformation::{GlobalMemoryStatusEx, MEMORYSTATUSEX};
    use windows_sys::Win32::System::Threading::GetSystemTimes;

    use crate::RawBatteryInfo;

    /// Restricts the process DLL search order to System32 to mitigate DLL hijacking (Finding BS).
    pub fn harden_process_dll_search_order() {
        // SAFETY: `SetDefaultDllDirectories` takes a bitmask constant (`LOAD_LIBRARY_SEARCH_SYSTEM32`)
        // with no pointer arguments or aliasing invariants.
        let _ = unsafe { SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32) };
    }

    /// Ignores Ctrl-C in the launcher process so the child Python process handles KeyboardInterrupt (Finding BT).
    pub fn ignore_console_ctrl_c() {
        // SAFETY: Passing `None` and `1` (TRUE) to `SetConsoleCtrlHandler` is explicitly defined
        // by Win32 to mark the calling process as ignoring CTRL_C_EVENT.
        let _ = unsafe { SetConsoleCtrlHandler(None, 1) };
    }

    /// Reads system memory stats via `GlobalMemoryStatusEx`.
    /// Returns `(total_bytes, avail_bytes, load_pct)` if successful, or `None` if failed.
    pub fn read_memory() -> Option<(u64, u64, u32)> {
        // SAFETY: `MEMORYSTATUSEX` is a plain C struct of integer fields where all-zero is valid.
        let mut stat: MEMORYSTATUSEX = unsafe { std::mem::zeroed() };
        stat.dwLength = size_of::<MEMORYSTATUSEX>() as u32;

        // SAFETY: `stat` is a properly allocated and aligned MEMORYSTATUSEX struct on the stack,
        // with `dwLength` correctly initialized to `sizeof(MEMORYSTATUSEX)`.
        let ret = unsafe { GlobalMemoryStatusEx(&mut stat) };
        if ret != 0 {
            Some((stat.ullTotalPhys, stat.ullAvailPhys, stat.dwMemoryLoad))
        } else {
            None
        }
    }

    /// Reads system cumulative CPU times via `GetSystemTimes`.
    /// Returns `(idle_time, total_time)` in 100-ns FILETIME ticks.
    pub fn read_cpu_times() -> Option<(u64, u64)> {
        // SAFETY: `FILETIME` is a plain C struct of two `u32` fields where all-zero is valid.
        let mut idle: FILETIME = unsafe { std::mem::zeroed() };
        // SAFETY: `FILETIME` is a plain C struct of two `u32` fields where all-zero is valid.
        let mut kernel: FILETIME = unsafe { std::mem::zeroed() };
        // SAFETY: `FILETIME` is a plain C struct of two `u32` fields where all-zero is valid.
        let mut user: FILETIME = unsafe { std::mem::zeroed() };

        // SAFETY: Pointers passed to `GetSystemTimes` point to valid, aligned, zero-initialized
        // `FILETIME` structures on the stack.
        let ret = unsafe { GetSystemTimes(&mut idle, &mut kernel, &mut user) };
        if ret != 0 {
            let i = ((idle.dwHighDateTime as u64) << 32) | (idle.dwLowDateTime as u64);
            let k = ((kernel.dwHighDateTime as u64) << 32) | (kernel.dwLowDateTime as u64);
            let u = ((user.dwHighDateTime as u64) << 32) | (user.dwLowDateTime as u64);
            // In Windows, kernel time includes idle time. Total time = kernel + user.
            Some((i, k + u))
        } else {
            None
        }
    }

    /// Measures CPU load percentage by taking two samples `sample_ms` apart.
    pub fn read_cpu_load(sample_ms: u64) -> Option<f64> {
        let t0 = read_cpu_times()?;
        if sample_ms == 0 {
            return None;
        }
        sleep(Duration::from_millis(sample_ms));
        let t1 = read_cpu_times()?;

        let d_total = t1.1.saturating_sub(t0.1);
        let d_idle = t1.0.saturating_sub(t0.0);

        if d_total == 0 {
            return None;
        }

        let load = (1.0 - (d_idle as f64 / d_total as f64)) * 100.0;
        let clamped = load.clamp(0.0, 100.0);
        Some((clamped * 10.0).round() / 10.0)
    }

    /// Reads battery status via `GetSystemPowerStatus`.
    /// Returns `None` if battery is not present (desktop) or if API fails.
    pub fn read_battery() -> Option<RawBatteryInfo> {
        // SAFETY: `SYSTEM_POWER_STATUS` is a plain C struct of integer fields where all-zero is valid.
        let mut status: SYSTEM_POWER_STATUS = unsafe { std::mem::zeroed() };

        // SAFETY: `status` is a valid, aligned, zeroed `SYSTEM_POWER_STATUS` structure on the stack.
        let ret = unsafe { GetSystemPowerStatus(&mut status) };
        if ret == 0 {
            return None;
        }

        // Bit 7 (128) indicates no system battery.
        if (status.BatteryFlag & 128) != 0 {
            return None;
        }

        let percent = if status.BatteryLifePercent == 255 {
            None
        } else {
            Some(status.BatteryLifePercent as f64)
        };

        let on_ac = if status.ACLineStatus == 255 {
            None
        } else {
            Some(status.ACLineStatus == 1)
        };

        Some(RawBatteryInfo { percent, on_ac })
    }
}

#[cfg(not(windows))]
mod imp {
    use crate::RawBatteryInfo;

    pub fn harden_process_dll_search_order() {}

    pub fn ignore_console_ctrl_c() {}

    pub fn read_memory() -> Option<(u64, u64, u32)> {
        None
    }

    pub fn read_cpu_times() -> Option<(u64, u64)> {
        None
    }

    pub fn read_cpu_load(_sample_ms: u64) -> Option<f64> {
        None
    }

    pub fn read_battery() -> Option<RawBatteryInfo> {
        None
    }
}

/// Restricts the process DLL search order to System32 on Windows (no-op on other OSes).
pub fn harden_process_dll_search_order() {
    imp::harden_process_dll_search_order();
}

/// Ignores Ctrl-C in the current process on Windows so a child process handles it (no-op on other OSes).
pub fn ignore_console_ctrl_c() {
    imp::ignore_console_ctrl_c();
}

/// Reads system memory stats via `GlobalMemoryStatusEx` on Windows.
/// Returns `(total_bytes, avail_bytes, load_pct)` if successful, or `None` on non-Windows/failure.
pub fn read_memory() -> Option<(u64, u64, u32)> {
    imp::read_memory()
}

/// Reads system cumulative CPU times via `GetSystemTimes` on Windows.
/// Returns `(idle_time, total_time)` in 100-ns FILETIME ticks, or `None` on non-Windows/failure.
pub fn read_cpu_times() -> Option<(u64, u64)> {
    imp::read_cpu_times()
}

/// Measures CPU load percentage by taking two samples `sample_ms` apart.
pub fn read_cpu_load(sample_ms: u64) -> Option<f64> {
    imp::read_cpu_load(sample_ms)
}

/// Reads battery status via `GetSystemPowerStatus` on Windows.
pub fn read_battery() -> Option<RawBatteryInfo> {
    imp::read_battery()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_memory_read_no_panic() {
        #[cfg(windows)]
        {
            let mem = read_memory();
            assert!(mem.is_some());
            let (tot, avail, load) = mem.unwrap();
            assert!(tot > 0);
            assert!(avail <= tot);
            assert!(load <= 100);
        }
        #[cfg(not(windows))]
        {
            assert!(read_memory().is_none());
        }
    }

    #[test]
    fn test_cpu_times_monotonic() {
        #[cfg(windows)]
        {
            let t0 = read_cpu_times();
            assert!(t0.is_some());
            std::thread::sleep(std::time::Duration::from_millis(15));
            let t1 = read_cpu_times();
            assert!(t1.is_some());
            let (i0, tot0) = t0.unwrap();
            let (i1, tot1) = t1.unwrap();
            assert!(tot1 >= tot0);
            assert!(i1 >= i0);
        }
        #[cfg(not(windows))]
        {
            assert!(read_cpu_times().is_none());
        }
    }
}
