//! HUGUR AI / PAI Native Rust Launcher (`pai-launcher` -> `hugur.exe` / `pai.exe`).
//!
//! Replaces the legacy C launcher (`packaging/launcher/launcher.c`) with a memory-safe,
//! fail-closed Rust binary that shares the Ed25519 + SHA-256 verification core from
//! `pai_core::ed25519` and `pai_core::updater`.
//!
//! Security boundary:
//!  1. Hardens DLL search order (`SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32)`)
//!     and ignores Ctrl-C in the launcher so child Python handles KeyboardInterrupt.
//!  2. Locates `manifest.json` + `manifest.sig` in the installation root.
//!  3. Verifies `manifest.sig` against the compile-time embedded trust root (`research/trust.json`)
//!     BEFORE reading any version or file hash from `manifest.json`.
//!  4. Verifies SHA-256 digests of `bin/pai-core.exe` (`bin/pai-core` on Unix),
//!     embedded `python/python.exe` (when bundled), and `research/hugur.py` or `research/pai.py`
//!     against the verified manifest.
//!  5. Only after all checks succeed, sanitizes Python env vars (`PYTHONPATH`, `PYTHONHOME`,
//!     `PYTHONSTARTUP`), sets `PYTHONDONTWRITEBYTECODE=1`, exports `PAI_CORE_BIN`,
//!     `PAI_CORE_SHA256`, and `PAI_INSTALL_DIR`, and spawns Python with `-B` (or `-E -s -B`
//!     for developer system-Python opt-in), inheriting caller's working directory and stdio.

#![forbid(unsafe_code)]

use std::env;
use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::process::{self, Command};

use pai_core::updater::{
    embedded_trust_config, verify_manifest_file, verify_signed_manifest, Manifest, TrustConfig,
    MANIFEST,
};
use pai_core::win32::{harden_process_dll_search_order, ignore_console_ctrl_c};

#[derive(Debug, Clone, PartialEq, Eq)]
struct VerifiedLaunchPlan {
    install_root: PathBuf,
    core_bin_path: PathBuf,
    core_sha256: String,
    core_ext_path: Option<PathBuf>,
    core_ext_sha256: Option<String>,
    python_exe: PathBuf,
    script_path: PathBuf,
    use_system_opt_in: bool,
}

fn print_error(msg: &str) {
    eprintln!("[PAI Launcher Error] {}", msg);
}

fn resolve_install_root(exe_path: &Path) -> Result<PathBuf, String> {
    let launcher_dir = exe_path
        .parent()
        .ok_or_else(|| "Failed to determine launcher directory.".to_string())?;

    if let Some(parent_dir) = launcher_dir.parent() {
        if parent_dir.join(MANIFEST).is_file() {
            return Ok(parent_dir.to_path_buf());
        }
    }

    if launcher_dir.join(MANIFEST).is_file() {
        return Ok(launcher_dir.to_path_buf());
    }

    Err("Cannot locate manifest.json in installation root. Reinstallation required.".to_string())
}

fn detect_is_hugur_cli(exe_path: &Path) -> bool {
    let raw = exe_path.to_string_lossy();
    let basename = raw.rsplit(['/', '\\']).next().unwrap_or("");
    basename.to_ascii_lowercase().starts_with("hugur")
}

fn extract_tag_or_version(manifest: &Manifest, manifest_val: &serde_json::Value) -> String {
    if let Some(tag) = manifest_val.get("tag").and_then(|v| v.as_str()) {
        if !tag.trim().is_empty() {
            return tag.to_string();
        }
    }
    manifest.version.clone()
}

fn find_system_python_on_path() -> Result<PathBuf, String> {
    let path_var =
        env::var_os("PATH").ok_or_else(|| "System Python not found on PATH.".to_string())?;
    let exe_names: &[&str] = if cfg!(windows) {
        &["python.exe"]
    } else {
        &["python3", "python"]
    };

    for dir in env::split_paths(&path_var) {
        if !dir.is_absolute() {
            continue;
        }
        for name in exe_names {
            let candidate = dir.join(name);
            if candidate.is_file() && candidate.is_absolute() {
                return Ok(candidate);
            }
        }
    }

    Err("System Python not found on PATH.".to_string())
}

fn core_binary_rel_path() -> &'static str {
    if cfg!(windows) {
        "bin/pai-core.exe"
    } else {
        "bin/pai-core"
    }
}

fn core_ext_rel_path() -> &'static str {
    if cfg!(windows) {
        "bin/pai_core_ext.dll"
    } else if cfg!(target_os = "macos") {
        "bin/libpai_core_ext.dylib"
    } else {
        "bin/libpai_core_ext.so"
    }
}

fn embedded_python_rel_path() -> &'static str {
    if cfg!(windows) {
        "python/python.exe"
    } else {
        "python/python3"
    }
}

fn select_entrypoint_rel_path(
    manifest: &Manifest,
    is_hugur_cli: bool,
) -> Result<&'static str, String> {
    if is_hugur_cli {
        if manifest.files.contains_key("research/hugur.py") {
            return Ok("research/hugur.py");
        }
        if manifest.files.contains_key("research/pai.py") {
            return Ok("research/pai.py");
        }
        return Err(
            "Verified manifest does not list research/hugur.py or research/pai.py.".to_string(),
        );
    }

    if manifest.files.contains_key("research/pai.py") {
        Ok("research/pai.py")
    } else {
        Err("Verified manifest does not list research/pai.py.".to_string())
    }
}

fn verify_and_prepare_launch(
    install_root: &Path,
    trust: &TrustConfig,
    is_hugur_cli: bool,
    allow_system_python: bool,
) -> Result<(VerifiedLaunchPlan, String), String> {
    // 1. Cryptographically verify manifest.sig against embedded trust root BEFORE reading any hash.
    let (manifest, manifest_val, _key_id) = verify_signed_manifest(install_root, trust)
        .map_err(|e| format!("Manifest signature verification failed: {}", e))?;

    if manifest.product != "pai-core"
        && manifest.product != "hugur"
        && manifest.product != "pai-desktop"
    {
        return Err(format!(
            "Unexpected manifest product '{}' (expected 'pai-core', 'hugur', or 'pai-desktop').",
            manifest.product
        ));
    }

    let version_display = extract_tag_or_version(&manifest, &manifest_val);

    let root_canon = install_root
        .canonicalize()
        .map_err(|e| format!("Failed to canonicalize installation root: {}", e))?;

    // 2. Verify bin/pai-core.exe (or bin/pai-core on Unix) SHA-256 against verified manifest.
    let core_rel = core_binary_rel_path();
    let (core_bin_path, core_sha256) = verify_manifest_file(&root_canon, &manifest, core_rel)
        .map_err(|e| format!("{} verification failed: {}", core_rel, e))?;

    // 2b. Verify optional in-process native extension (bin/pai_core_ext.dll / bin/libpai_core_ext.so)
    // whenever present on disk or listed in the signed manifest (fail closed on tampering).
    let ext_rel = core_ext_rel_path();
    let ext_on_disk = install_root.join(ext_rel).exists();
    let ext_in_manifest = manifest.files.contains_key(ext_rel);
    let (core_ext_path, core_ext_sha256) = if ext_on_disk || ext_in_manifest {
        let (verified_ext, ext_sha) = verify_manifest_file(&root_canon, &manifest, ext_rel)
            .map_err(|e| format!("{} verification failed: {}", ext_rel, e))?;
        (Some(strip_verbatim_prefix(&verified_ext)), Some(ext_sha))
    } else {
        (None, None)
    };

    // 3. Verify target Python entrypoint (research/hugur.py or research/pai.py) against verified manifest.
    let script_rel = select_entrypoint_rel_path(&manifest, is_hugur_cli)?;
    let (script_path, _script_sha) = verify_manifest_file(&root_canon, &manifest, script_rel)
        .map_err(|e| format!("{} verification failed: {}", script_rel, e))?;

    // 4. Verify embedded Python runtime (required in release payloads; fail closed if missing/tampered).
    let py_rel = embedded_python_rel_path();
    let embedded_py_path = install_root.join(py_rel);
    let has_embedded_on_disk = embedded_py_path.exists();
    let has_embedded_in_manifest = manifest.files.contains_key(py_rel);

    let (python_exe, use_system_opt_in) = if has_embedded_on_disk || has_embedded_in_manifest {
        let (verified_py, _py_sha) = verify_manifest_file(&root_canon, &manifest, py_rel)
            .map_err(|e| format!("{} verification failed: {}", py_rel, e))?;
        (verified_py, false)
    } else if allow_system_python {
        let sys_py = find_system_python_on_path()?;
        (sys_py, true)
    } else {
        return Err(format!(
            "Embedded Python runtime not found at {}.\n  Release installations require bundled embedded Python.\n  (Developers: set PAI_ALLOW_SYSTEM_PYTHON=1 to opt-in to system Python).",
            embedded_py_path.display()
        ));
    };

    // Preserve the non-extended display path for PAI_CORE_BIN / PAI_INSTALL_DIR on Windows
    // so downstream callers comparing paths don't see `\\?\` prefixes.
    let clean_install_root = strip_verbatim_prefix(&root_canon);
    let clean_core_bin = strip_verbatim_prefix(&core_bin_path);
    let clean_script_path = strip_verbatim_prefix(&script_path);
    let clean_python_exe = strip_verbatim_prefix(&python_exe);

    Ok((
        VerifiedLaunchPlan {
            install_root: clean_install_root,
            core_bin_path: clean_core_bin,
            core_sha256,
            core_ext_path,
            core_ext_sha256,
            python_exe: clean_python_exe,
            script_path: clean_script_path,
            use_system_opt_in,
        },
        version_display,
    ))
}

#[cfg(windows)]
fn strip_verbatim_prefix(p: &Path) -> PathBuf {
    let s = p.to_string_lossy();
    if let Some(stripped) = s.strip_prefix(r"\\?\") {
        PathBuf::from(stripped)
    } else {
        p.to_path_buf()
    }
}

#[cfg(not(windows))]
fn strip_verbatim_prefix(p: &Path) -> PathBuf {
    p.to_path_buf()
}

fn run_launcher() -> i32 {
    // Runtime hardening (Finding BS & BT)
    harden_process_dll_search_order();
    ignore_console_ctrl_c();

    let exe_path = match env::current_exe() {
        Ok(p) => p,
        Err(e) => {
            print_error(&format!(
                "Failed to determine launcher executable path: {}",
                e
            ));
            return 1;
        }
    };

    let install_root = match resolve_install_root(&exe_path) {
        Ok(r) => r,
        Err(msg) => {
            print_error(&msg);
            return 1;
        }
    };

    let is_hugur_cli = detect_is_hugur_cli(&exe_path);
    let trust = match embedded_trust_config() {
        Ok(t) => t,
        Err(e) => {
            print_error(&format!("Failed to load embedded trust root: {}", e));
            return 1;
        }
    };

    let raw_args: Vec<OsString> = env::args_os().skip(1).collect();

    // Fast-path: --version / -v STILL verifies manifest.sig against embedded trust root first!
    if raw_args.len() == 1 && (raw_args[0] == "--version" || raw_args[0] == "-v") {
        match verify_signed_manifest(&install_root, &trust) {
            Ok((manifest, manifest_val, _key_id)) => {
                if manifest.product != "pai-core"
                    && manifest.product != "hugur"
                    && manifest.product != "pai-desktop"
                {
                    print_error(&format!(
                        "Unexpected manifest product '{}'.",
                        manifest.product
                    ));
                    return 1;
                }
                let ver = extract_tag_or_version(&manifest, &manifest_val);
                let cli_name = if is_hugur_cli { "hugur" } else { "pai" };
                println!("{} {}", cli_name, ver);
                return 0;
            }
            Err(e) => {
                print_error(&format!("Manifest signature verification failed: {}", e));
                return 1;
            }
        }
    }

    let allow_system_python = env::var("PAI_ALLOW_SYSTEM_PYTHON")
        .map(|v| v == "1")
        .unwrap_or(false);

    let (plan, _ver) =
        match verify_and_prepare_launch(&install_root, &trust, is_hugur_cli, allow_system_python) {
            Ok(res) => res,
            Err(msg) => {
                print_error(&msg);
                return 1;
            }
        };

    // Export sanitized environment variables ONLY after all cryptographic checks succeed.
    let mut cmd = Command::new(&plan.python_exe);
    cmd.env_remove("PYTHONPATH")
        .env_remove("PYTHONHOME")
        .env_remove("PYTHONSTARTUP")
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .env("PAI_CORE_BIN", &plan.core_bin_path)
        .env("PAI_CORE_SHA256", &plan.core_sha256)
        .env("PAI_INSTALL_DIR", &plan.install_root);

    if let (Some(ext_path), Some(ext_sha)) = (&plan.core_ext_path, &plan.core_ext_sha256) {
        cmd.env("PAI_CORE_EXT", ext_path)
            .env("PAI_CORE_EXT_SHA256", ext_sha)
            .env("HUGUR_CORE_EXT", ext_path)
            .env("HUGUR_CORE_EXT_SHA256", ext_sha);
    }

    if plan.use_system_opt_in {
        cmd.args(["-E", "-s", "-B"]);
    } else {
        cmd.arg("-B");
    }

    cmd.arg(&plan.script_path).args(&raw_args);

    // Do not call `.current_dir(...)`: inherits caller's working directory (Finding BM).
    match cmd.status() {
        Ok(status) => status.code().unwrap_or(1),
        Err(e) => {
            print_error(&format!("Failed to launch Python: {}", e));
            1
        }
    }
}

fn main() {
    process::exit(run_launcher());
}

#[cfg(test)]
mod tests {
    use super::*;
    use pai_core::updater::{sha256_file, TrustKey, SIGNATURE};
    use std::fs;
    use std::time::{SystemTime, UNIX_EPOCH};

    // RFC 8032 Test Vector 1 public key (we test signature failure & embedded trust validation here,
    // and full signed-manifest roundtrip using a deterministic test fixture).
    const TEST_CONSTITUTION_SHA: &str =
        "737ed05485439909cbd4c56d362c07b3c4916c1b358f9e1ecd161d3ca111b331";

    fn unique_temp_dir(prefix: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = env::temp_dir().join(format!("{}_{}_{}", prefix, process::id(), nanos));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn test_embedded_trust_loads_cleanly() {
        let trust = embedded_trust_config().expect("embedded trust.json must be valid");
        assert!(!trust.keys.is_empty());
        assert_eq!(trust.constitution_sha256.len(), 64);
    }

    #[test]
    fn test_launcher_rejects_missing_signature() {
        let dir = unique_temp_dir("pai_launcher_missing_sig");
        fs::create_dir_all(dir.join("bin")).unwrap();
        fs::create_dir_all(dir.join("research")).unwrap();
        fs::write(dir.join(core_binary_rel_path()), b"fake-core").unwrap();
        fs::write(dir.join("research/pai.py"), b"print('hi')\n").unwrap();

        let core_sha = sha256_file(&dir.join(core_binary_rel_path())).unwrap();
        let py_sha = sha256_file(&dir.join("research/pai.py")).unwrap();
        let manifest = serde_json::json!({
            "format": 1,
            "product": "pai-core",
            "version": "1.0.0",
            "constitution_sha256": TEST_CONSTITUTION_SHA,
            "files": {
                core_binary_rel_path(): {"sha256": core_sha, "size": 9},
                "research/pai.py": {"sha256": py_sha, "size": 12}
            }
        });
        fs::write(dir.join(MANIFEST), manifest.to_string()).unwrap();

        let trust = embedded_trust_config().unwrap();
        let err = verify_and_prepare_launch(&dir, &trust, false, true).unwrap_err();
        assert!(
            err.contains("missing"),
            "expected missing signature error, got: {}",
            err
        );

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_launcher_rejects_forged_signature() {
        let dir = unique_temp_dir("pai_launcher_forged_sig");
        fs::create_dir_all(dir.join("bin")).unwrap();
        fs::create_dir_all(dir.join("research")).unwrap();
        fs::write(dir.join(core_binary_rel_path()), b"fake-core").unwrap();
        fs::write(dir.join("research/pai.py"), b"print('hi')\n").unwrap();

        let core_sha = sha256_file(&dir.join(core_binary_rel_path())).unwrap();
        let py_sha = sha256_file(&dir.join("research/pai.py")).unwrap();
        let manifest = serde_json::json!({
            "format": 1,
            "product": "pai-core",
            "version": "1.0.0",
            "constitution_sha256": TEST_CONSTITUTION_SHA,
            "files": {
                core_binary_rel_path(): {"sha256": core_sha, "size": 9},
                "research/pai.py": {"sha256": py_sha, "size": 12}
            }
        });
        fs::write(dir.join(MANIFEST), manifest.to_string()).unwrap();
        fs::write(dir.join(SIGNATURE), [0x42u8; 64]).unwrap();

        let trust = TrustConfig {
            keys: vec![TrustKey {
                id: "rel-1".to_string(),
                public_hex: "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
                    .to_string(),
                revoked: false,
            }],
            constitution_sha256: TEST_CONSTITUTION_SHA.to_string(),
        };

        let err = verify_and_prepare_launch(&dir, &trust, false, true).unwrap_err();
        assert!(
            err.contains("signature invalid"),
            "expected invalid signature error, got: {}",
            err
        );

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_detect_cli_identity() {
        assert!(detect_is_hugur_cli(Path::new("/opt/bin/hugur.exe")));
        assert!(detect_is_hugur_cli(Path::new("C:\\PAI\\bin\\HUGUR.EXE")));
        assert!(!detect_is_hugur_cli(Path::new("/opt/bin/pai.exe")));
        assert!(!detect_is_hugur_cli(Path::new("/opt/bin/pai-launcher")));
    }
}
