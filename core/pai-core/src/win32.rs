//! Hardware Telemetry Snapshot Module (VS3)
//!
//! Delegates platform-specific Win32 FFI calls to the isolated `win32-telemetry`
//! crate while keeping `pai-core` strictly `#![forbid(unsafe_code)]`.

use serde::{Deserialize, Serialize};
use std::time::{SystemTime, UNIX_EPOCH};

use crate::tier::{calculate_budget, BatteryInfo, HardwareBudget};

pub const SCHEMA_VERSION: u32 = 1;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SystemSnapshot {
    pub schema_version: u32,
    pub timestamp: f64,
    pub source: String,
    pub platform: String,
    pub cpu_cores: usize,
    pub cpu_load_pct: Option<f64>,
    pub total_ram_gb: Option<f64>,
    pub avail_ram_gb: Option<f64>,
    pub avail_ram_mb: Option<f64>,
    pub memory_load_pct: Option<f64>,
    pub battery: Option<BatteryInfo>,
    pub budget: HardwareBudget,
}

/// Restricts the process DLL search order to System32 on Windows (no-op on other OSes).
pub fn harden_process_dll_search_order() {
    win32_telemetry::harden_process_dll_search_order();
}

/// Ignores Ctrl-C in the current process on Windows so a child process handles it (no-op on other OSes).
pub fn ignore_console_ctrl_c() {
    win32_telemetry::ignore_console_ctrl_c();
}

/// Gathers a complete system hardware telemetry snapshot matching Schema v1.
pub fn get_system_snapshot(cpu_sample_ms: u64) -> SystemSnapshot {
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0);

    let cores = std::thread::available_parallelism()
        .map(|p| p.get())
        .unwrap_or(1);

    let mem_opt = win32_telemetry::read_memory();
    let cpu_load = win32_telemetry::read_cpu_load(cpu_sample_ms);
    let battery = win32_telemetry::read_battery().map(|raw| BatteryInfo {
        percent: raw.percent,
        on_ac: raw.on_ac,
    });

    let (total_ram_gb, avail_ram_gb, avail_ram_mb, memory_load_pct, source) = match mem_opt {
        Some((tot_b, avail_b, load_pct)) => {
            let tot_gb = ((tot_b as f64 / (1024.0 * 1024.0 * 1024.0)) * 100.0).round() / 100.0;
            let av_gb = ((avail_b as f64 / (1024.0 * 1024.0 * 1024.0)) * 100.0).round() / 100.0;
            let av_mb = ((avail_b as f64 / (1024.0 * 1024.0)) * 10.0).round() / 10.0;
            (
                Some(tot_gb),
                Some(av_gb),
                Some(av_mb),
                Some(load_pct as f64),
                if cfg!(windows) {
                    "win32-kernel32".to_string()
                } else {
                    "unavailable".to_string()
                },
            )
        }
        None => (None, None, None, None, "unavailable".to_string()),
    };

    let budget = calculate_budget(
        avail_ram_mb,
        memory_load_pct,
        cpu_load,
        battery.clone(),
        cores,
    );

    SystemSnapshot {
        schema_version: SCHEMA_VERSION,
        timestamp: now,
        source,
        platform: if cfg!(windows) {
            "win32".to_string()
        } else {
            "other".to_string()
        },
        cpu_cores: cores,
        cpu_load_pct: cpu_load,
        total_ram_gb,
        avail_ram_gb,
        avail_ram_mb,
        memory_load_pct,
        battery,
        budget,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_snapshot_generation() {
        let snapshot = get_system_snapshot(10);
        assert_eq!(snapshot.schema_version, 1);
        assert!(snapshot.cpu_cores >= 1);
        assert!(snapshot.timestamp > 0.0);

        #[cfg(windows)]
        {
            assert_eq!(snapshot.source, "win32-kernel32");
            assert_eq!(snapshot.platform, "win32");
            assert!(snapshot.total_ram_gb.is_some());
            assert!(snapshot.avail_ram_mb.is_some());
            assert!(snapshot.memory_load_pct.is_some());
        }
    }
}
