//! Personal Agentic AI - Rust Core CLI (VS2 & VS3)
//!
//! Provides:
//! - `--conformance <dir>` runner and `--differential <file>` tester (VS2)
//! - `--telemetry [--json]` native Win32 hardware telemetry inspection (VS3)

#![forbid(unsafe_code)]

use std::env;
use std::path::{Path, PathBuf};
use std::process;

use crate::conformance::{run_all_conformance, run_differential_validation};
use crate::updater::{embedded_trust_config, verify_release};
use crate::win32::{get_system_snapshot, SystemSnapshot};

const DEFAULT_BINARY_NAME: &str = "hugur-core";
const PKG_VERSION: &str = env!("CARGO_PKG_VERSION");

fn resolve_binary_name(argv0: Option<&str>) -> String {
    let Some(raw) = argv0.map(str::trim).filter(|s| !s.is_empty()) else {
        return DEFAULT_BINARY_NAME.to_string();
    };
    let file_name = raw.rsplit(['/', '\\']).next().unwrap_or("");
    let stem =
        if file_name.len() >= 4 && file_name[file_name.len() - 4..].eq_ignore_ascii_case(".exe") {
            &file_name[..file_name.len() - 4]
        } else {
            file_name
        };
    let trimmed = stem.trim();
    if trimmed.is_empty() {
        DEFAULT_BINARY_NAME.to_string()
    } else {
        trimmed.to_string()
    }
}

fn format_version_line(argv0: Option<&str>) -> String {
    format!("{} {}", resolve_binary_name(argv0), PKG_VERSION)
}

fn help_text() -> String {
    [
        format!("HUGUR AI Core v{PKG_VERSION} (VS2 & VS3)"),
        String::new(),
        "USAGE:".to_string(),
        "    hugur-core [OPTIONS]   (alias: pai-core [OPTIONS])".to_string(),
        String::new(),
        "OPTIONS:".to_string(),
        "    --conformance <DIR>      Run tier, URL, ingest, and verify_loop conformance vectors from DIR".to_string(),
        "                             (defaults to ../research/conformance if omitted)".to_string(),
        "    --differential <FILE>    Run differential fuzz validation dataset from FILE".to_string(),
        "    --bridge, --json-bridge  Run JSON-in/JSON-out IPC bridge reading stdin, writing stdout".to_string(),
        "    --bridge-stream          Run persistent NDJSON IPC worker reading stdin, writing stdout".to_string(),
        "    --verify-release <DIR>   Verify signed release directory against embedded trust root".to_string(),
        "    --product <NAME>         Expected manifest product for --verify-release (default: pai-core)".to_string(),
        "    --telemetry              Query and display host hardware telemetry (Win32)".to_string(),
        "    --json                   Emit JSON output (used with --telemetry)".to_string(),
        "    --help, -h               Print this help message and exit".to_string(),
        "    --version, -v            Print version information and exit".to_string(),
    ]
    .join("\n")
}

fn print_help() {
    println!("{}", help_text());
}

fn print_telemetry_human(snap: &SystemSnapshot) {
    println!(
        "HUGUR AI Hardware Telemetry Snapshot (Schema v{})",
        snap.schema_version
    );
    println!("--------------------------------------------------");
    println!("Platform:         {}", snap.platform);
    println!("Source:           {}", snap.source);
    println!("CPU Cores:        {}", snap.cpu_cores);
    match snap.cpu_load_pct {
        Some(load) => println!("CPU Load:         {:.1}%", load),
        None => println!("CPU Load:         n/a"),
    }
    match (snap.total_ram_gb, snap.avail_ram_gb, snap.memory_load_pct) {
        (Some(tot), Some(av), Some(load)) => {
            println!(
                "Memory:           {:.2} GB total, {:.2} GB available ({:.0}% load)",
                tot, av, load
            );
        }
        _ => println!("Memory:           unavailable"),
    }
    match snap.battery {
        Some(ref b) => {
            let pct_str = b
                .percent
                .map(|p| format!("{:.0}%", p))
                .unwrap_or_else(|| "unknown".into());
            let ac_str = b
                .on_ac
                .map(|ac| if ac { "on AC" } else { "battery" })
                .unwrap_or("unknown");
            println!("Battery:          {} ({})", pct_str, ac_str);
        }
        None => println!("Battery:          none (desktop/unsupported)"),
    }
    println!("--------------------------------------------------");
    println!("Compute Tier:     {:?}", snap.budget.compute_tier);
    println!("Max Context:      {} bytes", snap.budget.max_context_bytes);
    println!("Speculation:      {}", snap.budget.allow_speculation);
    println!("Thread Limit:     {}", snap.budget.thread_pool_limit);
    if !snap.budget.reasons.is_empty() {
        println!("Reasons:          {}", snap.budget.reasons.join(", "));
    }
}

pub fn run_cli() {
    let args: Vec<String> = env::args().collect();

    if args.len() <= 1 {
        print_help();
        return;
    }

    let mut i = 1;
    let mut conformance_dir: Option<PathBuf> = None;
    let mut differential_file: Option<PathBuf> = None;
    let mut verify_release_dir: Option<PathBuf> = None;
    let mut verify_product = String::from("pai-core");
    let mut telemetry_mode = false;
    let mut json_output = false;
    let mut bridge_mode = false;
    let mut bridge_stream_mode = false;

    while i < args.len() {
        match args[i].as_str() {
            "--help" | "-h" => {
                print_help();
                return;
            }
            "--version" | "-v" => {
                println!("{}", format_version_line(args.first().map(String::as_str)));
                return;
            }
            "--bridge" | "--json-bridge" => {
                bridge_mode = true;
            }
            "--bridge-stream" => {
                bridge_stream_mode = true;
            }
            "--telemetry" => {
                telemetry_mode = true;
            }
            "--json" => {
                json_output = true;
            }
            "--verify-release" => {
                if i + 1 < args.len() && !args[i + 1].starts_with('-') {
                    verify_release_dir = Some(PathBuf::from(&args[i + 1]));
                    i += 1;
                } else {
                    eprintln!("Error: --verify-release requires a directory path argument");
                    process::exit(1);
                }
            }
            "--product" => {
                if i + 1 < args.len() && !args[i + 1].starts_with('-') {
                    verify_product = args[i + 1].clone();
                    i += 1;
                } else {
                    eprintln!("Error: --product requires a product name argument");
                    process::exit(1);
                }
            }
            "--conformance" => {
                if i + 1 < args.len() && !args[i + 1].starts_with('-') {
                    conformance_dir = Some(PathBuf::from(&args[i + 1]));
                    i += 1;
                } else {
                    conformance_dir = Some(PathBuf::from("../research/conformance"));
                }
            }
            "--differential" => {
                if i + 1 < args.len() && !args[i + 1].starts_with('-') {
                    differential_file = Some(PathBuf::from(&args[i + 1]));
                    i += 1;
                } else {
                    eprintln!("Error: --differential requires a file path argument");
                    process::exit(1);
                }
            }
            other => {
                eprintln!("Error: Unknown argument '{}'", other);
                print_help();
                process::exit(1);
            }
        }
        i += 1;
    }

    if bridge_stream_mode {
        if let Err(e) = crate::bridge::run_bridge_stream() {
            eprintln!("Error running bridge stream: {}", e);
            process::exit(1);
        }
        return;
    }

    if let Some(ref rel_dir) = verify_release_dir {
        if !rel_dir.is_dir() {
            eprintln!(
                "Error: Release directory does not exist: {}",
                rel_dir.display()
            );
            process::exit(1);
        }
        let trust = match embedded_trust_config() {
            Ok(t) => t,
            Err(e) => {
                eprintln!("Error: Failed to load embedded trust root: {}", e);
                process::exit(1);
            }
        };
        match verify_release(rel_dir, &trust, &verify_product, false, None) {
            Ok(verified) => {
                if json_output {
                    match serde_json::to_string_pretty(&verified) {
                        Ok(json) => println!("{}", json),
                        Err(e) => {
                            eprintln!("Error: Failed to serialize verification result: {}", e);
                            process::exit(1);
                        }
                    }
                } else {
                    println!(
                        "[OK] Release verified (version={}, key_id={}, files={}).",
                        verified.version,
                        verified.key_id,
                        verified.files.len()
                    );
                }
                return;
            }
            Err(e) => {
                eprintln!("Error: Release verification failed: {}", e);
                process::exit(1);
            }
        }
    }

    if bridge_mode {
        if let Err(e) = crate::bridge::run_bridge() {
            eprintln!("Error running bridge: {}", e);
            process::exit(1);
        }
        return;
    }

    if telemetry_mode {
        let snapshot = get_system_snapshot(50);
        if json_output {
            match serde_json::to_string_pretty(&snapshot) {
                Ok(json) => println!("{}", json),
                Err(e) => {
                    eprintln!("Error: Failed to serialize telemetry snapshot: {}", e);
                    process::exit(1);
                }
            }
        } else {
            print_telemetry_human(&snapshot);
        }
        return;
    }

    if let Some(ref file) = differential_file {
        if !file.exists() {
            eprintln!(
                "Error: Differential dataset file does not exist: {}",
                file.display()
            );
            process::exit(1);
        }

        match run_differential_validation(file) {
            Ok((tier_count, url_count, ingest_count, verify_loop_count)) => {
                println!(
                    "Differential validation SUCCESS: {} tier cases, {} URL cases, {} ingest cases, {} verify_loop cases compared (0 mismatches).",
                    tier_count, url_count, ingest_count, verify_loop_count
                );
            }
            Err(err) => {
                eprintln!("Differential validation FAILURE: {}", err);
                process::exit(1);
            }
        }
    }

    if let Some(ref dir) = conformance_dir {
        println!("Running PAI conformance vectors from: {}", dir.display());
        if !dir.exists() {
            eprintln!(
                "Error: Conformance directory does not exist: {}",
                dir.display()
            );
            process::exit(1);
        }

        match run_all_conformance(Path::new(dir)) {
            Ok((tier_count, url_count, ingest_count, verify_loop_count)) => {
                println!(
                    "Conformance SUCCESS: {} tier vectors, {} URL vectors, {} ingest vectors, {} verify_loop vectors passed (0 failures).",
                    tier_count, url_count, ingest_count, verify_loop_count
                );
            }
            Err(err) => {
                eprintln!("Conformance FAILURE: {}", err);
                process::exit(1);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn format_version_uses_cargo_pkg_version_and_invoked_binary_name() {
        let expected_ver = env!("CARGO_PKG_VERSION");
        assert_eq!(
            format_version_line(Some("/usr/local/bin/hugur-core")),
            format!("hugur-core {}", expected_ver)
        );
        assert_eq!(
            format_version_line(Some(r"C:\Program Files\HUGUR\pai-core.exe")),
            format!("pai-core {}", expected_ver)
        );
        assert_eq!(
            format_version_line(Some("HUGUR-CORE.EXE")),
            format!("HUGUR-CORE {}", expected_ver)
        );
    }

    #[test]
    fn format_version_falls_back_to_hugur_core_when_argv0_missing_or_empty() {
        let expected = format!("hugur-core {}", env!("CARGO_PKG_VERSION"));
        assert_eq!(format_version_line(None), expected);
        assert_eq!(format_version_line(Some("")), expected);
        assert_eq!(format_version_line(Some("   ")), expected);
        assert_eq!(format_version_line(Some("/")), expected);
        assert_eq!(format_version_line(Some(".exe")), expected);
    }

    #[test]
    fn help_text_includes_cargo_pkg_version_and_all_four_conformance_suites() {
        let help = help_text();
        assert!(
            help.contains(&format!("HUGUR AI Core v{}", env!("CARGO_PKG_VERSION"))),
            "help text should include CARGO_PKG_VERSION: {}",
            help
        );
        let conformance_line = help
            .lines()
            .find(|line| line.contains("--conformance <DIR>"))
            .expect("help text must include --conformance <DIR>");
        for suite in ["tier", "URL", "ingest", "verify_loop"] {
            assert!(
                conformance_line.contains(suite),
                "--conformance help line missing suite '{}': {}",
                suite,
                conformance_line
            );
        }
    }
}
