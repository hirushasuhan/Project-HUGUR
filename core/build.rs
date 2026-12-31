#![forbid(unsafe_code)]

// Build-time SHA-256 (shared from `src/sha256.rs`) for binding compiled binary to repository
// conformance vector files, embedding `research/trust.json` at compile time, and configuring
// Windows `pai-launcher` resources without adding external build-dependencies.
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

#[allow(dead_code)]
#[path = "src/sha256.rs"]
mod sha256;

fn normalize_crlf(bytes: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'\r' && i + 1 < bytes.len() && bytes[i + 1] == b'\n' {
            out.push(b'\n');
            i += 2;
        } else {
            out.push(bytes[i]);
            i += 1;
        }
    }
    out
}

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-changed=src/sha256.rs");
    let manifest_dir = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap_or_else(|_| ".".into()));
    // Cargo always provides OUT_DIR to build scripts; fail the build immediately if absent.
    #[allow(clippy::expect_used)]
    let out_dir = PathBuf::from(env::var("OUT_DIR").expect("OUT_DIR"));

    // 1. Conformance vector hash binding
    let conformance_dir = manifest_dir.join("../research/conformance");
    let vector_files = [
        "tier_policy_vectors.json",
        "url_policy_vectors.json",
        "ingest_vectors.json",
        "verify_loop_vectors.json",
        "ed25519_vectors.json",
    ];

    let mut hasher = sha256::Sha256Hasher::new();
    let mut any_found = false;

    for vf in &vector_files {
        let p = conformance_dir.join(vf);
        println!("cargo:rerun-if-changed={}", p.display());
        if let Ok(bytes) = fs::read(&p) {
            hasher.update(vf.as_bytes());
            let normalized = normalize_crlf(&bytes);
            hasher.update(&normalized);
            any_found = true;
        }
    }

    let hash_hex = if any_found {
        sha256::hex_encode(&hasher.finalize())
    } else {
        // Fallback constant if compiled without research directory
        "38909e2ae897dff3bd5bbabaf930546a951bbfeec4771ccf0e4a650a1f8768c1".to_string()
    };

    println!("cargo:rustc-env=PAI_CONFORMANCE_VECTORS_HASH={}", hash_hex);

    // 2. Embed research/trust.json at compile time (key rotation triggers clean rebuild).
    // A compile-time-only PAI_EMBED_TRUST_JSON override is supported for test harnesses;
    // there is no runtime override surface.
    println!("cargo:rerun-if-env-changed=PAI_EMBED_TRUST_JSON");
    let trust_src = match env::var("PAI_EMBED_TRUST_JSON") {
        Ok(custom) if !custom.trim().is_empty() => PathBuf::from(custom),
        _ => manifest_dir.join("../research/trust.json"),
    };
    println!("cargo:rerun-if-changed={}", trust_src.display());

    let trust_contents = fs::read_to_string(&trust_src).unwrap_or_else(|e| {
        // Build script must fail closed if the embedded trust root cannot be read.
        #[allow(clippy::panic)]
        {
            panic!(
                "Failed to read trust root file '{}': {}",
                trust_src.display(),
                e
            )
        }
    });
    let trust_dest = out_dir.join("embedded_trust.json");
    fs::write(&trust_dest, trust_contents).unwrap_or_else(|e| {
        // Build script must fail closed if the embedded trust root cannot be written.
        #[allow(clippy::panic)]
        {
            panic!(
                "Failed to write embedded trust root '{}': {}",
                trust_dest.display(),
                e
            )
        }
    });

    // 3. Windows launcher PE hardening flags and icon resource
    let target_os = env::var("CARGO_CFG_TARGET_OS").unwrap_or_default();
    if target_os == "windows" {
        configure_windows_launcher(&manifest_dir, &out_dir);
    }
}

fn configure_windows_launcher(manifest_dir: &Path, out_dir: &Path) {
    let target_env = env::var("CARGO_CFG_TARGET_ENV").unwrap_or_default();

    if target_env == "msvc" {
        println!("cargo:rustc-link-arg-bin=pai-launcher=/DYNAMICBASE");
        println!("cargo:rustc-link-arg-bin=pai-launcher=/NXCOMPAT");
        println!("cargo:rustc-link-arg-bin=pai-launcher=/HIGHENTROPYVA");
    } else if target_env == "gnu" {
        println!("cargo:rustc-link-arg-bin=pai-launcher=-Wl,--dynamicbase");
        println!("cargo:rustc-link-arg-bin=pai-launcher=-Wl,--nxcompat");
        println!("cargo:rustc-link-arg-bin=pai-launcher=-Wl,--high-entropy-va");
    }

    let ico_path = manifest_dir
        .join("..")
        .join("packaging")
        .join("assets")
        .join("pai.ico");
    println!("cargo:rerun-if-changed={}", ico_path.display());

    if !ico_path.is_file() {
        return;
    }

    let ico_canonical = fs::canonicalize(&ico_path).unwrap_or(ico_path);
    let ico_str = ico_canonical
        .to_string_lossy()
        .trim_start_matches(r"\\?\")
        .replace('\\', "/");

    let rc_path = out_dir.join("pai_launcher.rc");
    let rc_content = format!("1 ICON \"{}\"\n", ico_str);
    if fs::write(&rc_path, rc_content).is_err() {
        return;
    }

    if target_env == "msvc" {
        let res_path = out_dir.join("pai_launcher.res");
        if let Some(rc_exe) = find_rc_exe() {
            let status = Command::new(rc_exe)
                .arg("/nologo")
                .arg(format!("/fo{}", res_path.display()))
                .arg(&rc_path)
                .status();
            if let Ok(st) = status {
                if st.success() && res_path.is_file() {
                    println!(
                        "cargo:rustc-link-arg-bin=pai-launcher={}",
                        res_path.display()
                    );
                }
            }
        }
    } else if target_env == "gnu" {
        let obj_path = out_dir.join("pai_launcher_res.o");
        let status = Command::new("windres")
            .arg("-i")
            .arg(&rc_path)
            .arg("-o")
            .arg(&obj_path)
            .status();
        if let Ok(st) = status {
            if st.success() && obj_path.is_file() {
                println!(
                    "cargo:rustc-link-arg-bin=pai-launcher={}",
                    obj_path.display()
                );
            }
        }
    }
}

fn find_rc_exe() -> Option<PathBuf> {
    if let Ok(output) = Command::new("rc.exe").arg("/?").output() {
        if output.status.success() || !output.stdout.is_empty() || !output.stderr.is_empty() {
            return Some(PathBuf::from("rc.exe"));
        }
    }

    let kits_bin = PathBuf::from(r"C:\Program Files (x86)\Windows Kits\10\bin");
    if let Ok(entries) = fs::read_dir(&kits_bin) {
        let mut versions: Vec<PathBuf> = entries
            .filter_map(|e| e.ok().map(|e| e.path()))
            .filter(|p| p.is_dir())
            .collect();
        versions.sort();
        versions.reverse();
        for ver_dir in versions {
            let candidate = ver_dir.join("x64").join("rc.exe");
            if candidate.is_file() {
                return Some(candidate);
            }
        }
    }
    None
}
