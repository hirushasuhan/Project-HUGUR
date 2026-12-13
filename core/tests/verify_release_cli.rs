//! Integration tests for `pai-core --verify-release <dir>`.

#![deny(unsafe_code)]

use std::fs;
use std::path::PathBuf;
use std::process::Command;

use pai_core::updater::{validate_trust_config, TrustConfig};

fn pai_core_bin() -> PathBuf {
    PathBuf::from(env!("CARGO_BIN_EXE_pai-core"))
}

fn temp_test_dir(name: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!(
        "pai_verify_release_cli_{}_{}",
        name,
        std::process::id()
    ));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).expect("create temp test dir");
    dir
}

#[test]
fn embedded_research_trust_json_is_valid() {
    let raw = include_str!("../../research/trust.json");
    let trust: TrustConfig = serde_json::from_str(raw).expect("parse research/trust.json");
    validate_trust_config(&trust).expect("validate research/trust.json");
    assert!(!trust.keys.is_empty());
}

#[test]
fn verify_release_requires_directory_argument() {
    let out = Command::new(pai_core_bin())
        .arg("--verify-release")
        .output()
        .expect("run pai-core --verify-release");
    assert!(!out.status.success());
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert!(
        stderr.contains("--verify-release requires a directory path argument"),
        "unexpected stderr: {}",
        stderr
    );
}

#[test]
fn verify_release_rejects_nonexistent_directory() {
    let missing = std::env::temp_dir().join(format!(
        "pai_verify_release_nonexistent_{}",
        std::process::id()
    ));
    let _ = fs::remove_dir_all(&missing);
    let out = Command::new(pai_core_bin())
        .arg("--verify-release")
        .arg(&missing)
        .output()
        .expect("run pai-core --verify-release on missing dir");
    assert!(!out.status.success());
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert!(
        stderr.contains("directory does not exist"),
        "unexpected stderr: {}",
        stderr
    );
}

#[test]
fn verify_release_rejects_missing_signature() {
    let dir = temp_test_dir("missing_sig");
    fs::write(
        dir.join("manifest.json"),
        r#"{"format":1,"product":"pai-core","version":"1.0.0","constitution_sha256":"737ed05485439909cbd4c56d362c07b3c4916c1b358f9e1ecd161d3ca111b331","files":{}}"#,
    )
    .unwrap();

    let out = Command::new(pai_core_bin())
        .arg("--verify-release")
        .arg(&dir)
        .output()
        .expect("run pai-core --verify-release without sig");
    assert!(!out.status.success());
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert!(
        stderr.contains("manifest or signature missing"),
        "unexpected stderr: {}",
        stderr
    );

    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn verify_release_rejects_invalid_signature() {
    let dir = temp_test_dir("invalid_sig");
    fs::write(
        dir.join("manifest.json"),
        r#"{"format":1,"product":"pai-core","version":"1.0.0","constitution_sha256":"737ed05485439909cbd4c56d362c07b3c4916c1b358f9e1ecd161d3ca111b331","files":{}}"#,
    )
    .unwrap();
    fs::write(dir.join("manifest.sig"), [0u8; 64]).unwrap();

    let out = Command::new(pai_core_bin())
        .arg("--verify-release")
        .arg(&dir)
        .output()
        .expect("run pai-core --verify-release with bad sig");
    assert!(!out.status.success());
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert!(
        stderr.contains("signature invalid"),
        "unexpected stderr: {}",
        stderr
    );

    let _ = fs::remove_dir_all(&dir);
}
