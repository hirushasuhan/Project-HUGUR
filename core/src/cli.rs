//! Personal Agentic AI - Rust Core CLI (VS2 & VS3)
//!
//! Provides:
//! - `--conformance <dir>` runner and `--differential <file>` tester (VS2)
//! - `--telemetry [--json]` native Win32 hardware telemetry inspection (VS3)

#![forbid(unsafe_code)]

use std::env;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::process;

use crate::conformance::{run_all_conformance, run_differential_validation};
use crate::updater::{embedded_trust_config, verify_release, VerifiedRelease};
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

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CliOptions {
    pub conformance_dir: Option<PathBuf>,
    pub differential_file: Option<PathBuf>,
    pub verify_release_dir: Option<PathBuf>,
    pub verify_product: String,
    pub telemetry_mode: bool,
    pub json_output: bool,
    pub bridge_mode: bool,
    pub bridge_stream_mode: bool,
}

impl Default for CliOptions {
    fn default() -> Self {
        Self {
            conformance_dir: None,
            differential_file: None,
            verify_release_dir: None,
            verify_product: String::from("pai-core"),
            telemetry_mode: false,
            json_output: false,
            bridge_mode: false,
            bridge_stream_mode: false,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CliCommand {
    Help,
    Version,
    Run(CliOptions),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CliParseError {
    pub message: String,
    pub show_help: bool,
}

impl CliParseError {
    fn new(message: impl Into<String>, show_help: bool) -> Self {
        Self {
            message: message.into(),
            show_help,
        }
    }
}

pub trait CliRunner {
    fn run_bridge_stream(&mut self) -> Result<(), String>;
    fn run_bridge(&mut self) -> Result<(), String>;
    fn verify_release(&mut self, dir: &Path, product: &str) -> Result<VerifiedRelease, String>;
    fn get_system_snapshot(&mut self, cpu_sample_ms: u64) -> SystemSnapshot;
    fn run_differential(&mut self, file: &Path) -> Result<(usize, usize, usize, usize), String>;
    fn run_conformance(&mut self, dir: &Path) -> Result<(usize, usize, usize, usize, usize), String>;
}

pub struct DefaultCliRunner;

impl CliRunner for DefaultCliRunner {
    fn run_bridge_stream(&mut self) -> Result<(), String> {
        crate::bridge::run_bridge_stream()
            .map_err(|e| format!("Error running bridge stream: {}", e))
    }

    fn run_bridge(&mut self) -> Result<(), String> {
        crate::bridge::run_bridge().map_err(|e| format!("Error running bridge: {}", e))
    }

    fn verify_release(&mut self, dir: &Path, product: &str) -> Result<VerifiedRelease, String> {
        let trust = embedded_trust_config()
            .map_err(|e| format!("Error: Failed to load embedded trust root: {}", e))?;
        verify_release(dir, &trust, product, false, None)
            .map_err(|e| format!("Error: Release verification failed: {}", e))
    }

    fn get_system_snapshot(&mut self, cpu_sample_ms: u64) -> SystemSnapshot {
        get_system_snapshot(cpu_sample_ms)
    }

    fn run_differential(&mut self, file: &Path) -> Result<(usize, usize, usize, usize), String> {
        run_differential_validation(file)
    }

    fn run_conformance(&mut self, dir: &Path) -> Result<(usize, usize, usize, usize, usize), String> {
        run_all_conformance(dir)
    }
}

fn write_help<W: Write>(out: &mut W) -> io::Result<()> {
    writeln!(out, "HUGUR AI Core v0.1.0 (VS2 & VS3)")?;
    writeln!(out)?;
    writeln!(out, "USAGE:")?;
    writeln!(
        out,
        "    hugur-core [OPTIONS]   (alias: pai-core [OPTIONS])"
    )?;
    writeln!(out)?;
    writeln!(out, "OPTIONS:")?;
    writeln!(
        out,
        "    --conformance <DIR>      Run tier and URL policy conformance vectors from DIR"
    )?;
    writeln!(
        out,
        "                             (defaults to ../research/conformance if omitted)"
    )?;
    writeln!(
        out,
        "    --differential <FILE>    Run differential fuzz validation dataset from FILE"
    )?;
    writeln!(
        out,
        "    --bridge, --json-bridge  Run JSON-in/JSON-out IPC bridge reading stdin, writing stdout"
    )?;
    writeln!(
        out,
        "    --bridge-stream          Run persistent NDJSON IPC worker reading stdin, writing stdout"
    )?;
    writeln!(
        out,
        "    --verify-release <DIR>   Verify signed release directory against embedded trust root"
    )?;
    writeln!(
        out,
        "    --product <NAME>         Expected manifest product for --verify-release (default: pai-core)"
    )?;
    writeln!(
        out,
        "    --telemetry              Query and display host hardware telemetry (Win32)"
    )?;
    writeln!(
        out,
        "    --json                   Emit JSON output (used with --telemetry)"
    )?;
    writeln!(
        out,
        "    --help, -h               Print this help message and exit"
    )?;
    writeln!(
        out,
        "    --version, -v            Print version information and exit"
    )?;
    Ok(())
}

fn write_telemetry_human<W: Write>(out: &mut W, snap: &SystemSnapshot) -> io::Result<()> {
    writeln!(
        out,
        "HUGUR AI Hardware Telemetry Snapshot (Schema v{})",
        snap.schema_version
    )?;
    writeln!(out, "--------------------------------------------------")?;
    writeln!(out, "Platform:         {}", snap.platform)?;
    writeln!(out, "Source:           {}", snap.source)?;
    writeln!(out, "CPU Cores:        {}", snap.cpu_cores)?;
    match snap.cpu_load_pct {
        Some(load) => writeln!(out, "CPU Load:         {:.1}%", load)?,
        None => writeln!(out, "CPU Load:         n/a")?,
    }
    match (snap.total_ram_gb, snap.avail_ram_gb, snap.memory_load_pct) {
        (Some(tot), Some(av), Some(load)) => {
            writeln!(
                out,
                "Memory:           {:.2} GB total, {:.2} GB available ({:.0}% load)",
                tot, av, load
            )?;
        }
        _ => writeln!(out, "Memory:           unavailable")?,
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
            writeln!(out, "Battery:          {} ({})", pct_str, ac_str)?;
        }
        None => writeln!(out, "Battery:          none (desktop/unsupported)")?,
    }
    writeln!(out, "--------------------------------------------------")?;
    writeln!(out, "Compute Tier:     {:?}", snap.budget.compute_tier)?;
    writeln!(
        out,
        "Max Context:      {} bytes",
        snap.budget.max_context_bytes
    )?;
    writeln!(out, "Speculation:      {}", snap.budget.allow_speculation)?;
    writeln!(out, "Thread Limit:     {}", snap.budget.thread_pool_limit)?;
    if !snap.budget.reasons.is_empty() {
        writeln!(out, "Reasons:          {}", snap.budget.reasons.join(", "))?;
    }
    Ok(())
}

/// Parses CLI arguments (including `argv[0]`) into a structured `CliCommand` without performing I/O.
pub fn parse_args<I, S>(args: I) -> Result<CliCommand, CliParseError>
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let args: Vec<String> = args.into_iter().map(|s| s.as_ref().to_string()).collect();

    if args.len() <= 1 {
        return Ok(CliCommand::Help);
    }

    let mut i = 1;
    let mut opts = CliOptions::default();

    while i < args.len() {
        match args[i].as_str() {
            "--help" | "-h" => return Ok(CliCommand::Help),
            "--version" | "-v" => return Ok(CliCommand::Version),
            "--bridge" | "--json-bridge" => {
                opts.bridge_mode = true;
            }
            "--bridge-stream" => {
                opts.bridge_stream_mode = true;
            }
            "--telemetry" => {
                opts.telemetry_mode = true;
            }
            "--json" => {
                opts.json_output = true;
            }
            "--verify-release" => {
                if i + 1 < args.len() && !args[i + 1].starts_with('-') {
                    opts.verify_release_dir = Some(PathBuf::from(&args[i + 1]));
                    i += 1;
                } else {
                    return Err(CliParseError::new(
                        "Error: --verify-release requires a directory path argument",
                        false,
                    ));
                }
            }
            "--product" => {
                if i + 1 < args.len() && !args[i + 1].starts_with('-') {
                    opts.verify_product = args[i + 1].clone();
                    i += 1;
                } else {
                    return Err(CliParseError::new(
                        "Error: --product requires a product name argument",
                        false,
                    ));
                }
            }
            "--conformance" => {
                if i + 1 < args.len() && !args[i + 1].starts_with('-') {
                    opts.conformance_dir = Some(PathBuf::from(&args[i + 1]));
                    i += 1;
                } else {
                    opts.conformance_dir = Some(PathBuf::from("../research/conformance"));
                }
            }
            "--differential" => {
                if i + 1 < args.len() && !args[i + 1].starts_with('-') {
                    opts.differential_file = Some(PathBuf::from(&args[i + 1]));
                    i += 1;
                } else {
                    return Err(CliParseError::new(
                        "Error: --differential requires a file path argument",
                        false,
                    ));
                }
            }
            other => {
                return Err(CliParseError::new(
                    format!("Error: Unknown argument '{}'", other),
                    true,
                ));
            }
        }
        i += 1;
    }

    Ok(CliCommand::Run(opts))
}

/// Executes a parsed `CliCommand` using injectable output writers and runner hooks.
pub fn execute_cli<WOut: Write, WErr: Write, R: CliRunner>(
    command: CliCommand,
    stdout: &mut WOut,
    stderr: &mut WErr,
    runner: &mut R,
) -> Result<(), i32> {
    let opts = match command {
        CliCommand::Help => {
            let _ = write_help(stdout);
            return Ok(());
        }
        CliCommand::Version => {
            let _ = writeln!(stdout, "{}", format_version_line(env::args().next().as_deref()));
            return Ok(());
        }
        CliCommand::Run(opts) => opts,
    };

    if opts.bridge_stream_mode {
        if let Err(e) = runner.run_bridge_stream() {
            let _ = writeln!(stderr, "{}", e);
            return Err(1);
        }
        return Ok(());
    }

    if let Some(ref rel_dir) = opts.verify_release_dir {
        if !rel_dir.is_dir() {
            let _ = writeln!(
                stderr,
                "Error: Release directory does not exist: {}",
                rel_dir.display()
            );
            return Err(1);
        }
        match runner.verify_release(rel_dir, &opts.verify_product) {
            Ok(verified) => {
                if opts.json_output {
                    match serde_json::to_string_pretty(&verified) {
                        Ok(json) => {
                            let _ = writeln!(stdout, "{}", json);
                        }
                        Err(e) => {
                            let _ = writeln!(
                                stderr,
                                "Error: Failed to serialize verification result: {}",
                                e
                            );
                            return Err(1);
                        }
                    }
                } else {
                    let _ = writeln!(
                        stdout,
                        "[OK] Release verified (version={}, key_id={}, files={}).",
                        verified.version,
                        verified.key_id,
                        verified.files.len()
                    );
                }
                return Ok(());
            }
            Err(e) => {
                let _ = writeln!(stderr, "{}", e);
                return Err(1);
            }
        }
    }

    if opts.bridge_mode {
        if let Err(e) = runner.run_bridge() {
            let _ = writeln!(stderr, "{}", e);
            return Err(1);
        }
        return Ok(());
    }

    if opts.telemetry_mode {
        let snapshot = runner.get_system_snapshot(50);
        if opts.json_output {
            match serde_json::to_string_pretty(&snapshot) {
                Ok(json) => {
                    let _ = writeln!(stdout, "{}", json);
                }
                Err(e) => {
                    let _ = writeln!(
                        stderr,
                        "Error: Failed to serialize telemetry snapshot: {}",
                        e
                    );
                    return Err(1);
                }
            }
        } else {
            let _ = write_telemetry_human(stdout, &snapshot);
        }
        return Ok(());
    }

    if let Some(ref file) = opts.differential_file {
        if !file.exists() {
            let _ = writeln!(
                stderr,
                "Error: Differential dataset file does not exist: {}",
                file.display()
            );
            return Err(1);
        }

        match runner.run_differential(file) {
            Ok((tier_count, url_count, ingest_count, verify_loop_count)) => {
                let _ = writeln!(
                    stdout,
                    "Differential validation SUCCESS: {} tier cases, {} URL cases, {} ingest cases, {} verify_loop cases compared (0 mismatches).",
                    tier_count, url_count, ingest_count, verify_loop_count
                );
            }
            Err(err) => {
                let _ = writeln!(stderr, "Differential validation FAILURE: {}", err);
                return Err(1);
            }
        }
    }

    if let Some(ref dir) = opts.conformance_dir {
        let _ = writeln!(
            stdout,
            "Running PAI conformance vectors from: {}",
            dir.display()
        );
        if !dir.exists() {
            let _ = writeln!(
                stderr,
                "Error: Conformance directory does not exist: {}",
                dir.display()
            );
            return Err(1);
        }

        match runner.run_conformance(Path::new(dir)) {
            Ok((tier_count, url_count, ingest_count, verify_loop_count, ed25519_count)) => {
                let _ = writeln!(
                    stdout,
                    "Conformance SUCCESS: {} tier vectors, {} URL vectors, {} ingest vectors, {} verify_loop vectors, {} ed25519 vectors passed (0 failures).",
                    tier_count, url_count, ingest_count, verify_loop_count, ed25519_count
                );
            }
            Err(err) => {
                let _ = writeln!(stderr, "Conformance FAILURE: {}", err);
                return Err(1);
            }
        }
    }

    Ok(())
}

pub fn run_cli() {
    let mut stdout = io::stdout().lock();
    let mut stderr = io::stderr().lock();

    let command = match parse_args(env::args()) {
        Ok(cmd) => cmd,
        Err(err) => {
            let _ = writeln!(stderr, "{}", err.message);
            if err.show_help {
                let _ = write_help(&mut stdout);
            }
            process::exit(1);
        }
    };

    let mut runner = DefaultCliRunner;
    if let Err(code) = execute_cli(command, &mut stdout, &mut stderr, &mut runner) {
        process::exit(code);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tier::{ComputeTier, HardwareBudget};

    struct MockCliRunner {
        calls: Vec<String>,
        bridge_stream_result: Result<(), String>,
        bridge_result: Result<(), String>,
        verify_result: Result<VerifiedRelease, String>,
        differential_result: Result<(usize, usize, usize, usize), String>,
        conformance_result: Result<(usize, usize, usize, usize, usize), String>,
    }

    impl MockCliRunner {
        fn ok_default() -> Self {
            Self {
                calls: Vec::new(),
                bridge_stream_result: Ok(()),
                bridge_result: Ok(()),
                verify_result: Ok(VerifiedRelease {
                    version: "1.2.3".to_string(),
                    key_id: "rel-1".to_string(),
                    files: vec!["a.bin".to_string(), "b.bin".to_string()],
                    manifest: serde_json::json!({"product": "pai-core", "version": "1.2.3"}),
                }),
                differential_result: Ok((10, 20, 30, 40)),
                conformance_result: Ok((5, 6, 7, 8, 9)),
            }
        }
    }

    impl CliRunner for MockCliRunner {
        fn run_bridge_stream(&mut self) -> Result<(), String> {
            self.calls.push("bridge_stream".to_string());
            self.bridge_stream_result.clone()
        }

        fn run_bridge(&mut self) -> Result<(), String> {
            self.calls.push("bridge".to_string());
            self.bridge_result.clone()
        }

        fn verify_release(&mut self, dir: &Path, product: &str) -> Result<VerifiedRelease, String> {
            self.calls
                .push(format!("verify_release:{}:{}", dir.display(), product));
            self.verify_result.clone()
        }

        fn get_system_snapshot(&mut self, cpu_sample_ms: u64) -> SystemSnapshot {
            self.calls.push(format!("telemetry:{}", cpu_sample_ms));
            SystemSnapshot {
                schema_version: 1,
                timestamp: 1234.5,
                source: "unavailable".to_string(),
                platform: "other".to_string(),
                cpu_cores: 4,
                cpu_load_pct: None,
                total_ram_gb: None,
                avail_ram_gb: None,
                avail_ram_mb: None,
                memory_load_pct: None,
                battery: None,
                budget: HardwareBudget {
                    compute_tier: ComputeTier::BALANCED,
                    max_context_bytes: 32_768,
                    allow_speculation: false,
                    thread_pool_limit: 2,
                    reasons: vec!["test-fallback".to_string()],
                },
            }
        }

        fn run_differential(
            &mut self,
            file: &Path,
        ) -> Result<(usize, usize, usize, usize), String> {
            self.calls.push(format!("differential:{}", file.display()));
            self.differential_result.clone()
        }

        fn run_conformance(&mut self, dir: &Path) -> Result<(usize, usize, usize, usize, usize), String> {
            self.calls.push(format!("conformance:{}", dir.display()));
            self.conformance_result.clone()
        }
    }

    #[test]
    fn test_parse_args_help_and_version() {
        assert_eq!(parse_args(["hugur-core"]).unwrap(), CliCommand::Help);
        assert_eq!(parse_args::<[&str; 0], &str>([]).unwrap(), CliCommand::Help);
        assert_eq!(
            parse_args(["hugur-core", "--help"]).unwrap(),
            CliCommand::Help
        );
        assert_eq!(parse_args(["hugur-core", "-h"]).unwrap(), CliCommand::Help);
        assert_eq!(
            parse_args(["hugur-core", "--version"]).unwrap(),
            CliCommand::Version
        );
        assert_eq!(
            parse_args(["hugur-core", "-v"]).unwrap(),
            CliCommand::Version
        );
    }

    #[test]
    fn test_parse_args_all_valid_flags_and_combinations() {
        // --verify-release with default product
        let cmd = parse_args(["hugur-core", "--verify-release", "dist/rel"]).unwrap();
        assert_eq!(
            cmd,
            CliCommand::Run(CliOptions {
                verify_release_dir: Some(PathBuf::from("dist/rel")),
                verify_product: "pai-core".to_string(),
                ..CliOptions::default()
            })
        );

        // --verify-release with explicit --product and --json
        let cmd = parse_args([
            "hugur-core",
            "--verify-release",
            "dist/rel",
            "--product",
            "hugur-desktop",
            "--json",
        ])
        .unwrap();
        assert_eq!(
            cmd,
            CliCommand::Run(CliOptions {
                verify_release_dir: Some(PathBuf::from("dist/rel")),
                verify_product: "hugur-desktop".to_string(),
                json_output: true,
                ..CliOptions::default()
            })
        );

        // --conformance default path when omitted or followed by another flag
        let cmd_default = parse_args(["hugur-core", "--conformance"]).unwrap();
        assert_eq!(
            cmd_default,
            CliCommand::Run(CliOptions {
                conformance_dir: Some(PathBuf::from("../research/conformance")),
                ..CliOptions::default()
            })
        );
        let cmd_followed = parse_args(["hugur-core", "--conformance", "--json"]).unwrap();
        assert_eq!(
            cmd_followed,
            CliCommand::Run(CliOptions {
                conformance_dir: Some(PathBuf::from("../research/conformance")),
                json_output: true,
                ..CliOptions::default()
            })
        );

        // --conformance explicit dir + --differential explicit file
        let cmd_both = parse_args([
            "hugur-core",
            "--conformance",
            "custom/conf",
            "--differential",
            "dataset.json",
        ])
        .unwrap();
        assert_eq!(
            cmd_both,
            CliCommand::Run(CliOptions {
                conformance_dir: Some(PathBuf::from("custom/conf")),
                differential_file: Some(PathBuf::from("dataset.json")),
                ..CliOptions::default()
            })
        );

        // --bridge, --json-bridge, --bridge-stream, --telemetry --json
        assert_eq!(
            parse_args(["pai-core", "--bridge"]).unwrap(),
            CliCommand::Run(CliOptions {
                bridge_mode: true,
                ..CliOptions::default()
            })
        );
        assert_eq!(
            parse_args(["pai-core", "--json-bridge"]).unwrap(),
            CliCommand::Run(CliOptions {
                bridge_mode: true,
                ..CliOptions::default()
            })
        );
        assert_eq!(
            parse_args(["pai-core", "--bridge-stream"]).unwrap(),
            CliCommand::Run(CliOptions {
                bridge_stream_mode: true,
                ..CliOptions::default()
            })
        );
        assert_eq!(
            parse_args(["pai-core", "--telemetry", "--json"]).unwrap(),
            CliCommand::Run(CliOptions {
                telemetry_mode: true,
                json_output: true,
                ..CliOptions::default()
            })
        );
    }

    #[test]
    fn test_parse_args_rejects_missing_values_and_unknown_flags() {
        // Missing value at end of args
        let err_vr = parse_args(["hugur-core", "--verify-release"]).unwrap_err();
        assert!(err_vr.message.contains("--verify-release requires"));
        assert!(!err_vr.show_help);

        // Missing value when next token starts with '-'
        let err_vr_flag = parse_args(["hugur-core", "--verify-release", "--json"]).unwrap_err();
        assert!(err_vr_flag.message.contains("--verify-release requires"));
        assert!(!err_vr_flag.show_help);

        let err_prod = parse_args(["hugur-core", "--product"]).unwrap_err();
        assert!(err_prod.message.contains("--product requires"));
        assert!(!err_prod.show_help);

        let err_prod_flag = parse_args(["hugur-core", "--product", "--telemetry"]).unwrap_err();
        assert!(err_prod_flag.message.contains("--product requires"));

        let err_diff = parse_args(["hugur-core", "--differential"]).unwrap_err();
        assert!(err_diff.message.contains("--differential requires"));
        assert!(!err_diff.show_help);

        let err_diff_flag = parse_args(["hugur-core", "--differential", "--json"]).unwrap_err();
        assert!(err_diff_flag.message.contains("--differential requires"));

        // Unknown flag must fail and request help output
        let err_unknown = parse_args(["hugur-core", "--not-a-real-flag"]).unwrap_err();
        assert!(err_unknown
            .message
            .contains("Unknown argument '--not-a-real-flag'"));
        assert!(err_unknown.show_help);
    }

    #[test]
    fn test_execute_cli_help_version_and_telemetry() {
        let mut runner = MockCliRunner::ok_default();
        let mut out = Vec::new();
        let mut err = Vec::new();

        execute_cli(CliCommand::Help, &mut out, &mut err, &mut runner).unwrap();
        let help_str = String::from_utf8(out.clone()).unwrap();
        assert!(help_str.contains("HUGUR AI Core v0.1.0"));
        assert!(help_str.contains("--verify-release"));
        assert!(err.is_empty());

        out.clear();
        execute_cli(CliCommand::Version, &mut out, &mut err, &mut runner).unwrap();
        assert_eq!(String::from_utf8(out.clone()).unwrap(), "pai-core 0.1.0\n");
        assert!(err.is_empty());

        // Telemetry human
        out.clear();
        let cmd_human = parse_args(["hugur-core", "--telemetry"]).unwrap();
        execute_cli(cmd_human, &mut out, &mut err, &mut runner).unwrap();
        let human_str = String::from_utf8(out.clone()).unwrap();
        assert!(human_str.contains("HUGUR AI Hardware Telemetry Snapshot"));
        assert!(human_str.contains("Memory:           unavailable"));
        assert!(human_str.contains("Reasons:          test-fallback"));

        // Telemetry JSON
        out.clear();
        let cmd_json = parse_args(["hugur-core", "--telemetry", "--json"]).unwrap();
        execute_cli(cmd_json, &mut out, &mut err, &mut runner).unwrap();
        let parsed: serde_json::Value = serde_json::from_slice(&out).unwrap();
        assert_eq!(parsed["schema_version"], 1);
        assert_eq!(parsed["source"], "unavailable");
        assert_eq!(parsed["platform"], "other");
    }

    #[test]
    fn test_execute_cli_bridge_and_error_paths() {
        let mut out = Vec::new();
        let mut err = Vec::new();

        // Bridge stream success and failure negative control
        let mut runner = MockCliRunner::ok_default();
        let cmd = parse_args(["hugur-core", "--bridge-stream"]).unwrap();
        execute_cli(cmd.clone(), &mut out, &mut err, &mut runner).unwrap();
        assert_eq!(runner.calls, vec!["bridge_stream"]);

        runner.bridge_stream_result = Err("Error running bridge stream: boom".to_string());
        let code = execute_cli(cmd, &mut out, &mut err, &mut runner).unwrap_err();
        assert_eq!(code, 1);
        assert!(String::from_utf8(err.clone()).unwrap().contains("boom"));

        // Bridge single-shot success and failure negative control
        err.clear();
        let mut runner = MockCliRunner::ok_default();
        let cmd = parse_args(["hugur-core", "--json-bridge"]).unwrap();
        execute_cli(cmd.clone(), &mut out, &mut err, &mut runner).unwrap();
        assert_eq!(runner.calls, vec!["bridge"]);

        runner.bridge_result = Err("Error running bridge: broken pipe".to_string());
        let code = execute_cli(cmd, &mut out, &mut err, &mut runner).unwrap_err();
        assert_eq!(code, 1);
        assert!(String::from_utf8(err).unwrap().contains("broken pipe"));
    }

    #[test]
    fn test_execute_cli_verify_release_differential_and_conformance() {
        let existing_dir = std::env::temp_dir();
        let missing_path =
            existing_dir.join(format!("pai_cli_definitely_missing_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&missing_path);

        let mut out = Vec::new();
        let mut err = Vec::new();
        let mut runner = MockCliRunner::ok_default();

        // Negative control: --verify-release on missing directory fails closed before invoking verifier
        let cmd_missing_rel = parse_args([
            "hugur-core",
            "--verify-release",
            missing_path.to_str().unwrap(),
        ])
        .unwrap();
        assert_eq!(
            execute_cli(cmd_missing_rel, &mut out, &mut err, &mut runner).unwrap_err(),
            1
        );
        assert!(String::from_utf8(err.clone())
            .unwrap()
            .contains("Release directory does not exist"));
        assert!(runner.calls.is_empty());

        // Positive control: --verify-release on existing directory (text & JSON)
        err.clear();
        let cmd_ok_rel = parse_args([
            "hugur-core",
            "--verify-release",
            existing_dir.to_str().unwrap(),
            "--product",
            "hugur-core",
        ])
        .unwrap();
        execute_cli(cmd_ok_rel, &mut out, &mut err, &mut runner).unwrap();
        assert!(String::from_utf8(out.clone())
            .unwrap()
            .contains("[OK] Release verified (version=1.2.3, key_id=rel-1, files=2)."));

        out.clear();
        let cmd_ok_rel_json = parse_args([
            "hugur-core",
            "--verify-release",
            existing_dir.to_str().unwrap(),
            "--json",
        ])
        .unwrap();
        execute_cli(cmd_ok_rel_json, &mut out, &mut err, &mut runner).unwrap();
        let verified_json: serde_json::Value = serde_json::from_slice(&out).unwrap();
        assert_eq!(verified_json["version"], "1.2.3");

        // Negative control: verifier failure returns exit code 1
        err.clear();
        runner.verify_result = Err("Error: Release verification failed: bad sig".to_string());
        let cmd_bad_rel = parse_args([
            "hugur-core",
            "--verify-release",
            existing_dir.to_str().unwrap(),
        ])
        .unwrap();
        assert_eq!(
            execute_cli(cmd_bad_rel, &mut out, &mut err, &mut runner).unwrap_err(),
            1
        );
        assert!(String::from_utf8(err.clone()).unwrap().contains("bad sig"));

        // Negative control: missing differential file and missing conformance dir
        err.clear();
        let cmd_missing_diff = parse_args([
            "hugur-core",
            "--differential",
            missing_path.to_str().unwrap(),
        ])
        .unwrap();
        assert_eq!(
            execute_cli(cmd_missing_diff, &mut out, &mut err, &mut runner).unwrap_err(),
            1
        );
        assert!(String::from_utf8(err.clone())
            .unwrap()
            .contains("Differential dataset file does not exist"));

        err.clear();
        let cmd_missing_conf = parse_args([
            "hugur-core",
            "--conformance",
            missing_path.to_str().unwrap(),
        ])
        .unwrap();
        assert_eq!(
            execute_cli(cmd_missing_conf, &mut out, &mut err, &mut runner).unwrap_err(),
            1
        );
        assert!(String::from_utf8(err.clone())
            .unwrap()
            .contains("Conformance directory does not exist"));

        // Positive control: existing conformance dir succeeds
        out.clear();
        err.clear();
        let cmd_ok_conf = parse_args([
            "hugur-core",
            "--conformance",
            existing_dir.to_str().unwrap(),
        ])
        .unwrap();
        execute_cli(cmd_ok_conf, &mut out, &mut err, &mut runner).unwrap();
        assert!(String::from_utf8(out)
            .unwrap()
            .contains("Conformance SUCCESS: 5 tier vectors, 6 URL vectors, 7 ingest vectors, 8 verify_loop vectors passed"));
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
