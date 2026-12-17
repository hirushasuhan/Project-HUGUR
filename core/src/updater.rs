//! Pure-Rust Signed-Release Updater Verification (Slice 4).
//!
//! Provides cryptographically-verified, fail-closed release verification:
//! - Ed25519 signature verification over exact manifest bytes
//! - Pinned Constitution hash validation against trust root
//! - Strict SemVer 2.0.0 syntax (without build metadata) and anti-rollback monotonic check
//! - Path traversal defenses (rejecting leading slashes, backslashes, colons, `..`, empty segments)
//! - Exact file size and SHA-256 hash validation
//! - Exhaustive directory walk ensuring no unlisted files exist in release package

#![forbid(unsafe_code)]

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;
use std::fs;
use std::path::{Component, Path, PathBuf};

use crate::ed25519;

pub const MANIFEST: &str = "manifest.json";
pub const SIGNATURE: &str = "manifest.sig";
pub const MAX_MANIFEST_BYTES: usize = 1024 * 1024; // 1 MiB
pub const MAX_SIGNATURE_BYTES: usize = 256;

/// Compile-time embedded trust root generated from `research/trust.json` by `core/build.rs`.
pub const EMBEDDED_TRUST_JSON: &str =
    include_str!(concat!(env!("OUT_DIR"), "/embedded_trust.json"));

/// Parses and validates the compile-time embedded trust root configuration.
pub fn embedded_trust_config() -> Result<TrustConfig, UpdaterError> {
    let trust: TrustConfig = serde_json::from_str(EMBEDDED_TRUST_JSON)
        .map_err(|e| UpdaterError::new(format!("embedded trust config malformed: {}", e)))?;
    validate_trust_config(&trust)?;
    Ok(trust)
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UpdaterError(pub String);

impl UpdaterError {
    pub fn new(msg: impl Into<String>) -> Self {
        Self(msg.into())
    }
}

impl std::fmt::Display for UpdaterError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}", self.0)
    }
}

impl std::error::Error for UpdaterError {}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TrustKey {
    pub id: String,
    pub public_hex: String,
    #[serde(default)]
    pub revoked: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TrustConfig {
    pub keys: Vec<TrustKey>,
    pub constitution_sha256: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct FileMeta {
    pub sha256: String,
    pub size: u64,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Manifest {
    pub format: u32,
    pub product: String,
    pub version: String,
    pub constitution_sha256: String,
    pub files: BTreeMap<String, FileMeta>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct VerifiedRelease {
    pub version: String,
    pub key_id: String,
    pub files: Vec<String>,
    pub manifest: Value,
}

#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub enum PrereleaseIdent {
    Numeric(u32),
    AlphaNumeric(String),
}

#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub struct SemVer {
    pub major: u32,
    pub minor: u32,
    pub patch: u32,
    pub is_stable: bool,
    pub prerelease: Vec<PrereleaseIdent>,
}

fn parse_u32_no_leading_zero(part: &str, full: &str) -> Result<u32, UpdaterError> {
    if part.is_empty() || !part.chars().all(|c| c.is_ascii_digit()) {
        return Err(UpdaterError::new(format!("bad version '{}'", full)));
    }
    if part.len() > 1 && part.starts_with('0') {
        return Err(UpdaterError::new(format!("bad version '{}'", full)));
    }
    part.parse::<u32>()
        .map_err(|_| UpdaterError::new(format!("bad version '{}'", full)))
}

pub fn parse_version(v: &str) -> Result<SemVer, UpdaterError> {
    if v.contains('+')
        || v.contains('/')
        || v.contains('\\')
        || v.contains("..")
        || v.contains('\0')
    {
        return Err(UpdaterError::new(format!("bad version '{}'", v)));
    }

    let (core, pre_opt) = match v.split_once('-') {
        Some((c, p)) => (c, Some(p)),
        None => (v, None),
    };

    let parts: Vec<&str> = core.split('.').collect();
    if parts.len() != 3 {
        return Err(UpdaterError::new(format!("bad version '{}'", v)));
    }

    let major = parse_u32_no_leading_zero(parts[0], v)?;
    let minor = parse_u32_no_leading_zero(parts[1], v)?;
    let patch = parse_u32_no_leading_zero(parts[2], v)?;

    let mut prerelease = Vec::new();
    let is_stable = match pre_opt {
        None => true,
        Some(pre) => {
            if pre.is_empty() {
                return Err(UpdaterError::new(format!("bad version '{}'", v)));
            }
            for ident in pre.split('.') {
                if ident.is_empty() || !ident.chars().all(|c| c.is_ascii_alphanumeric() || c == '-')
                {
                    return Err(UpdaterError::new(format!("bad version '{}'", v)));
                }
                if ident.chars().all(|c| c.is_ascii_digit()) {
                    let num = parse_u32_no_leading_zero(ident, v)?;
                    prerelease.push(PrereleaseIdent::Numeric(num));
                } else {
                    prerelease.push(PrereleaseIdent::AlphaNumeric(ident.to_string()));
                }
            }
            false
        }
    };

    Ok(SemVer {
        major,
        minor,
        patch,
        is_stable,
        prerelease,
    })
}

fn hex_to_bytes(hex_str: &str) -> Result<Vec<u8>, UpdaterError> {
    if !hex_str.len().is_multiple_of(2) {
        return Err(UpdaterError::new("invalid hex length"));
    }
    let mut out = Vec::with_capacity(hex_str.len() / 2);
    for i in 0..hex_str.len() / 2 {
        let byte = u8::from_str_radix(&hex_str[i * 2..i * 2 + 2], 16)
            .map_err(|_| UpdaterError::new("invalid hex digit"))?;
        out.push(byte);
    }
    Ok(out)
}

fn bytes_to_hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{:02x}", b)).collect()
}

pub fn sha256_from_file(file: fs::File, path: &Path) -> Result<String, UpdaterError> {
    use std::io::Read;
    let mut reader = std::io::BufReader::with_capacity(1024 * 1024, file);
    let mut hasher = crate::verify_loop::Sha256Hasher::new();
    let mut buf = [0u8; 64 * 1024];
    loop {
        let n = reader.read(&mut buf).map_err(|e| {
            UpdaterError::new(format!("failed to read file {}: {}", path.display(), e))
        })?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    let digest = hasher.finalize();
    Ok(bytes_to_hex(&digest))
}

pub fn sha256_file(path: &Path) -> Result<String, UpdaterError> {
    let file = fs::File::open(path)
        .map_err(|e| UpdaterError::new(format!("failed to open file {}: {}", path.display(), e)))?;
    let file_meta = file.metadata().map_err(|e| {
        UpdaterError::new(format!("failed to inspect file {}: {}", path.display(), e))
    })?;
    if !file_meta.file_type().is_file() {
        return Err(UpdaterError::new(format!(
            "not a regular file: {}",
            path.display()
        )));
    }
    sha256_from_file(file, path)
}

fn is_valid_sha256_hex(s: &str) -> bool {
    s.len() == 64
        && s.chars()
            .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
}

/// Parses raw signature bytes or 128-hex-character string with optional trailing whitespace.
pub fn parse_signature_bytes(raw_sig: &[u8]) -> Result<[u8; 64], UpdaterError> {
    if raw_sig.len() == 64 {
        Ok(raw_sig.try_into().unwrap())
    } else {
        match std::str::from_utf8(raw_sig) {
            Ok(s) => {
                let trimmed = s
                    .strip_suffix("\r\n")
                    .or_else(|| s.strip_suffix('\n'))
                    .unwrap_or(s);
                if trimmed.len() == 128 && trimmed.chars().all(|c| c.is_ascii_hexdigit()) {
                    let decoded = hex_to_bytes(trimmed)?;
                    if decoded.len() == 64 {
                        Ok(decoded.try_into().unwrap())
                    } else {
                        Err(UpdaterError::new("invalid signature length"))
                    }
                } else {
                    Err(UpdaterError::new(
                        "invalid signature format (must be 64 raw bytes or 128 hex digits)",
                    ))
                }
            }
            Err(_) => Err(UpdaterError::new("invalid signature encoding")),
        }
    }
}

/// Validates all keys in a trust config upfront (including revoked keys), ensuring valid hex and rejecting small-order keys.
pub fn validate_trust_config(trust: &TrustConfig) -> Result<(), UpdaterError> {
    if !is_valid_sha256_hex(&trust.constitution_sha256) {
        return Err(UpdaterError::new(
            "invalid constitution sha256 in trust config",
        ));
    }
    if trust.keys.is_empty() {
        return Err(UpdaterError::new("trust config contains no keys"));
    }
    for key in &trust.keys {
        if key.public_hex.len() != 64 || !key.public_hex.chars().all(|c| c.is_ascii_hexdigit()) {
            return Err(UpdaterError::new(format!(
                "invalid trust key hex for key {}",
                key.id
            )));
        }
        let pub_bytes_vec = hex_to_bytes(&key.public_hex)
            .map_err(|_| UpdaterError::new(format!("invalid trust key hex for key {}", key.id)))?;
        if pub_bytes_vec.len() != 32 {
            return Err(UpdaterError::new(format!(
                "invalid trust key length for key {}",
                key.id
            )));
        }
        let mut pub_bytes = [0u8; 32];
        pub_bytes.copy_from_slice(&pub_bytes_vec);

        if !ed25519::validate_trust_public_key(&pub_bytes) {
            return Err(UpdaterError::new(format!(
                "invalid curve point or small-order key for key {}",
                key.id
            )));
        }
    }
    Ok(())
}

fn read_bounded_regular_file(
    path: &Path,
    max_bytes: usize,
    label: &str,
) -> Result<Vec<u8>, UpdaterError> {
    use std::io::Read;

    let sym_meta = fs::symlink_metadata(path).map_err(|e| {
        if e.kind() == std::io::ErrorKind::NotFound {
            UpdaterError::new("manifest or signature missing")
        } else {
            UpdaterError::new(e.to_string())
        }
    })?;
    if sym_meta.file_type().is_symlink() {
        return Err(UpdaterError::new(format!("{} cannot be a symlink", label)));
    }
    if !sym_meta.file_type().is_file() {
        return Err(UpdaterError::new(format!(
            "{} is not a regular file",
            label
        )));
    }
    if sym_meta.len() > max_bytes as u64 {
        return Err(UpdaterError::new(format!("{} too large", label)));
    }

    let file = fs::File::open(path).map_err(|e| {
        if e.kind() == std::io::ErrorKind::NotFound {
            UpdaterError::new("manifest or signature missing")
        } else {
            UpdaterError::new(e.to_string())
        }
    })?;
    let file_meta = file
        .metadata()
        .map_err(|e| UpdaterError::new(e.to_string()))?;
    if !file_meta.file_type().is_file() {
        return Err(UpdaterError::new(format!(
            "{} is not a regular file",
            label
        )));
    }

    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if (file_meta.dev(), file_meta.ino()) != (sym_meta.dev(), sym_meta.ino()) {
            return Err(UpdaterError::new(format!(
                "{} replaced during verification",
                label
            )));
        }
    }

    if file_meta.len() > max_bytes as u64 {
        return Err(UpdaterError::new(format!("{} too large", label)));
    }

    let mut buf = Vec::new();
    file.take((max_bytes + 1) as u64)
        .read_to_end(&mut buf)
        .map_err(|e| UpdaterError::new(e.to_string()))?;
    if buf.len() > max_bytes {
        return Err(UpdaterError::new(format!("{} too large", label)));
    }
    Ok(buf)
}

/// Verifies `manifest.sig` against `trust` over the exact bytes of `manifest.json`,
/// rejecting symlinks, non-regular files, oversized manifests or signatures, invalid
/// signatures, format mismatches, Constitution hash mismatches, and empty file maps.
pub fn verify_signed_manifest(
    release_dir: &Path,
    trust: &TrustConfig,
) -> Result<(Manifest, Value, String), UpdaterError> {
    // Eagerly validate trust configuration: all keys (including revoked ones) must be valid and non-small-order
    validate_trust_config(trust)?;

    let mpath = release_dir.join(MANIFEST);
    let spath = release_dir.join(SIGNATURE);

    let manifest_bytes = read_bounded_regular_file(&mpath, MAX_MANIFEST_BYTES, "manifest")?;
    let raw_sig = read_bounded_regular_file(&spath, MAX_SIGNATURE_BYTES, "signature")?;

    let sig_bytes = parse_signature_bytes(&raw_sig)?;

    let mut verified_key_id: Option<String> = None;
    for key in &trust.keys {
        if key.revoked {
            continue;
        }
        let mut pub_bytes = [0u8; 32];
        let pub_bytes_vec = hex_to_bytes(&key.public_hex).unwrap();
        pub_bytes.copy_from_slice(&pub_bytes_vec);

        if ed25519::verify(&pub_bytes, &manifest_bytes, &sig_bytes) {
            verified_key_id = Some(key.id.clone());
            break;
        }
    }

    let key_id = match verified_key_id {
        Some(kid) => kid,
        None => {
            return Err(UpdaterError::new(
                "signature invalid or signed by an unknown/revoked key",
            ))
        }
    };

    let manifest_val: Value = serde_json::from_slice(&manifest_bytes)
        .map_err(|_| UpdaterError::new("malformed manifest"))?;

    // Validate format is strictly integer 1 (not boolean, not float)
    let fmt_val = manifest_val
        .get("format")
        .ok_or_else(|| UpdaterError::new("malformed manifest"))?;
    if !fmt_val.is_i64() && !fmt_val.is_u64() {
        return Err(UpdaterError::new("wrong manifest format or product"));
    }
    if fmt_val.as_i64() != Some(1) {
        return Err(UpdaterError::new("wrong manifest format or product"));
    }

    let manifest: Manifest = serde_json::from_value(manifest_val.clone())
        .map_err(|_| UpdaterError::new("malformed manifest"))?;

    if manifest.constitution_sha256 != trust.constitution_sha256 {
        return Err(UpdaterError::new(
            "Constitution hash differs from the pinned trust-root value",
        ));
    }

    if manifest.files.is_empty() {
        return Err(UpdaterError::new("manifest lists no files"));
    }

    Ok((manifest, manifest_val, key_id))
}

/// Verifies a single file listed in a verified `Manifest` against its size and SHA-256 digest,
/// rejecting path traversal, symlinks, directory escapes, and TOCTOU replacements.
pub fn verify_manifest_file(
    root: &Path,
    manifest: &Manifest,
    rel: &str,
) -> Result<(PathBuf, String), UpdaterError> {
    let meta = manifest
        .files
        .get(rel)
        .ok_or_else(|| UpdaterError::new(format!("file not listed in manifest: {}", rel)))?;

    if rel.starts_with('/') || rel.starts_with('\\') || rel.contains('\\') || rel.contains(':') {
        return Err(UpdaterError::new(format!(
            "unsafe path in manifest: {:?}",
            rel
        )));
    }
    let parts: Vec<&str> = rel.split('/').collect();
    if parts.iter().any(|&p| p == ".." || p == "." || p.is_empty()) {
        return Err(UpdaterError::new(format!(
            "unsafe path in manifest: {:?}",
            rel
        )));
    }

    let mut full_path = root.to_path_buf();
    for p in &parts {
        full_path.push(p);
    }

    if !full_path.exists() {
        return Err(UpdaterError::new(format!("listed file missing: {}", rel)));
    }

    // Symlink check
    let sym_meta =
        fs::symlink_metadata(&full_path).map_err(|e| UpdaterError::new(e.to_string()))?;
    if sym_meta.file_type().is_symlink() {
        return Err(UpdaterError::new(format!(
            "path escapes release directory: {:?}",
            rel
        )));
    }

    let canon_full = full_path
        .canonicalize()
        .map_err(|e| UpdaterError::new(e.to_string()))?;
    if !canon_full.starts_with(root) {
        return Err(UpdaterError::new(format!(
            "path escapes release directory: {:?}",
            rel
        )));
    }

    if !is_valid_sha256_hex(&meta.sha256) {
        return Err(UpdaterError::new(format!("bad digest entry for {}", rel)));
    }

    let file = fs::File::open(&canon_full)
        .map_err(|_| UpdaterError::new(format!("listed file missing: {}", rel)))?;
    let file_meta = file
        .metadata()
        .map_err(|e| UpdaterError::new(e.to_string()))?;
    if !file_meta.file_type().is_file() {
        return Err(UpdaterError::new(format!("listed file missing: {}", rel)));
    }
    if file_meta.len() != meta.size {
        return Err(UpdaterError::new(format!("size mismatch: {}", rel)));
    }

    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if (file_meta.dev(), file_meta.ino()) != (sym_meta.dev(), sym_meta.ino()) {
            return Err(UpdaterError::new(format!(
                "listed file replaced during verification: {}",
                rel
            )));
        }
    }

    let actual_sha = sha256_from_file(file, &canon_full)?;
    if actual_sha != meta.sha256 {
        return Err(UpdaterError::new(format!(
            "SHA-256 mismatch (tampered?): {}",
            rel
        )));
    }

    Ok((canon_full, meta.sha256.clone()))
}

/// Verifies a staged or distribution release directory against trusted signing keys and pinned constitution.
pub fn verify_release(
    release_dir: &Path,
    trust: &TrustConfig,
    expected_product: &str,
    check_rollback: bool,
    highest_seen_version: Option<&str>,
) -> Result<VerifiedRelease, UpdaterError> {
    let (manifest, manifest_val, key_id) = verify_signed_manifest(release_dir, trust)?;

    if manifest.product != expected_product {
        return Err(UpdaterError::new("wrong manifest format or product"));
    }

    let v = parse_version(&manifest.version)?;
    if check_rollback {
        if let Some(h) = highest_seen_version {
            let highest = parse_version(h)?;
            if v <= highest {
                return Err(UpdaterError::new(format!(
                    "version {} is not newer than highest seen {} (anti-rollback)",
                    manifest.version, h
                )));
            }
        }
    }

    let root = release_dir
        .canonicalize()
        .map_err(|e| UpdaterError::new(e.to_string()))?;

    for rel in manifest.files.keys() {
        verify_manifest_file(&root, &manifest, rel)?;
    }

    // Check for unlisted files in release directory via non-following walk
    let mut listed_set = std::collections::BTreeSet::new();
    for k in manifest.files.keys() {
        listed_set.insert(k.clone());
    }
    listed_set.insert(MANIFEST.to_string());
    listed_set.insert(SIGNATURE.to_string());

    verify_directory_entries(&root, &root, &listed_set)?;

    let mut sorted_files: Vec<String> = manifest.files.keys().cloned().collect();
    sorted_files.sort();

    Ok(VerifiedRelease {
        version: manifest.version,
        key_id,
        files: sorted_files,
        manifest: manifest_val,
    })
}

fn verify_directory_entries(
    base: &Path,
    current: &Path,
    listed: &std::collections::BTreeSet<String>,
) -> Result<(), UpdaterError> {
    let entries = fs::read_dir(current).map_err(|e| UpdaterError::new(e.to_string()))?;
    for entry in entries {
        let entry = entry.map_err(|e| UpdaterError::new(e.to_string()))?;
        let file_type = entry
            .file_type()
            .map_err(|e| UpdaterError::new(e.to_string()))?;
        let path = entry.path();
        if file_type.is_symlink() {
            return Err(UpdaterError::new(format!("symlink in release: {:?}", path)));
        }
        if file_type.is_dir() {
            verify_directory_entries(base, &path, listed)?;
        } else if file_type.is_file() {
            let rel = path
                .strip_prefix(base)
                .map_err(|e| UpdaterError::new(e.to_string()))?;
            let mut parts = Vec::new();
            for c in rel.components() {
                if let Component::Normal(os_str) = c {
                    parts.push(os_str.to_string_lossy().to_string());
                }
            }
            let rel_str = parts.join("/");
            if !listed.contains(&rel_str) {
                return Err(UpdaterError::new(format!(
                    "unlisted file in release: {}",
                    rel_str
                )));
            }
        } else {
            return Err(UpdaterError::new(format!(
                "special or non-regular file in release: {:?}",
                path
            )));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_parse_version() {
        assert_eq!(
            parse_version("0.3.0").unwrap(),
            SemVer {
                major: 0,
                minor: 3,
                patch: 0,
                is_stable: true,
                prerelease: vec![],
            }
        );
        assert_eq!(
            parse_version("10.200.34").unwrap(),
            SemVer {
                major: 10,
                minor: 200,
                patch: 34,
                is_stable: true,
                prerelease: vec![],
            }
        );
        assert_eq!(
            parse_version("1.5.4-beta.10").unwrap(),
            SemVer {
                major: 1,
                minor: 5,
                patch: 4,
                is_stable: false,
                prerelease: vec![
                    PrereleaseIdent::AlphaNumeric("beta".to_string()),
                    PrereleaseIdent::Numeric(10),
                ],
            }
        );
        assert_eq!(
            parse_version("1.0.0-0.alpha-1.01a").unwrap(),
            SemVer {
                major: 1,
                minor: 0,
                patch: 0,
                is_stable: false,
                prerelease: vec![
                    PrereleaseIdent::Numeric(0),
                    PrereleaseIdent::AlphaNumeric("alpha-1".to_string()),
                    PrereleaseIdent::AlphaNumeric("01a".to_string()),
                ],
            }
        );

        // Invalid syntax, build metadata, leading zeros, empty identifiers, path traversal
        for bad in [
            "0.3",
            "0.3.0.1",
            "v0.3.0",
            "0.3.x",
            "01.2.3",
            "1.02.3",
            "1.2.03",
            "1.0.0+build.1",
            "1.0.0-alpha+001",
            "1.0.0-",
            "1.0.0-.alpha",
            "1.0.0-alpha.",
            "1.0.0-alpha..1",
            "1.0.0-01",
            "1.0.0-beta.01",
            "1.0.0-beta.00",
            "1.0.0-alpha/1",
            "1.0.0-alpha\\1",
            "../1.0.0",
            "1.0.0-alpha beta",
            "4294967296.0.0",
            "1.0.0-4294967296",
        ] {
            assert!(
                parse_version(bad).is_err(),
                "expected parse_version({:?}) to fail",
                bad
            );
        }
    }

    #[test]
    fn test_semver_prerelease_ordering() {
        let ordered = [
            "1.0.0-alpha",
            "1.0.0-alpha.1",
            "1.0.0-alpha.beta",
            "1.0.0-beta",
            "1.0.0-beta.2",
            "1.0.0-beta.11",
            "1.0.0-rc.1",
            "1.0.0",
            "1.5.4-alpha.9",
            "1.5.4-beta.1",
            "1.5.4-beta.2",
            "1.5.4",
            "1.5.5",
        ];
        for pair in ordered.windows(2) {
            let left = parse_version(pair[0]).unwrap();
            let right = parse_version(pair[1]).unwrap();
            assert!(
                left < right,
                "expected {} < {}, got {:?} vs {:?}",
                pair[0],
                pair[1],
                left,
                right
            );
        }
        // Numeric prerelease identifier has lower precedence than alphanumeric
        assert!(parse_version("1.0.0-1").unwrap() < parse_version("1.0.0-alpha").unwrap());
        // ASCII case ordering: 'B' (66) < 'a' (97)
        assert!(parse_version("1.0.0-Beta").unwrap() < parse_version("1.0.0-alpha").unwrap());
    }

    #[test]
    fn test_valid_sha256_hex() {
        assert!(is_valid_sha256_hex(
            "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
        ));
        assert!(!is_valid_sha256_hex(
            "0123456789ABCDEF0123456789abcdef0123456789abcdef0123456789abcdef"
        ));
        assert!(!is_valid_sha256_hex("short"));
    }

    #[test]
    fn test_parse_signature_bytes() {
        let raw = [7u8; 64];
        assert_eq!(parse_signature_bytes(&raw).unwrap(), raw);

        let hex_128 = "a".repeat(128);
        assert!(parse_signature_bytes(hex_128.as_bytes()).is_ok());

        let hex_with_crlf = format!("{}\r\n", "b".repeat(128));
        assert!(parse_signature_bytes(hex_with_crlf.as_bytes()).is_ok());

        let hex_odd = "a".repeat(127);
        assert!(parse_signature_bytes(hex_odd.as_bytes()).is_err());

        let bad_chars = format!("{}gg", "a".repeat(126));
        assert!(parse_signature_bytes(bad_chars.as_bytes()).is_err());
    }

    #[test]
    fn test_validate_trust_config_rejections() {
        let valid_pk = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a";
        let const_hash = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";

        let valid_cfg = TrustConfig {
            constitution_sha256: const_hash.to_string(),
            keys: vec![TrustKey {
                id: "k1".to_string(),
                public_hex: valid_pk.to_string(),
                revoked: false,
            }],
        };
        assert!(validate_trust_config(&valid_cfg).is_ok());

        // Identity key rejected
        let id_pk = "0100000000000000000000000000000000000000000000000000000000000000";
        let id_cfg = TrustConfig {
            constitution_sha256: const_hash.to_string(),
            keys: vec![TrustKey {
                id: "k_id".to_string(),
                public_hex: id_pk.to_string(),
                revoked: false,
            }],
        };
        assert!(validate_trust_config(&id_cfg).is_err());

        // Order-2 key rejected
        let p2_pk = "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f";
        let p2_cfg = TrustConfig {
            constitution_sha256: const_hash.to_string(),
            keys: vec![TrustKey {
                id: "k_p2".to_string(),
                public_hex: p2_pk.to_string(),
                revoked: false,
            }],
        };
        assert!(validate_trust_config(&p2_cfg).is_err());

        // [valid_key, bad_hex_key] rejected eagerly
        let mixed_cfg = TrustConfig {
            constitution_sha256: const_hash.to_string(),
            keys: vec![
                TrustKey {
                    id: "valid".to_string(),
                    public_hex: valid_pk.to_string(),
                    revoked: false,
                },
                TrustKey {
                    id: "bad".to_string(),
                    public_hex: "not-hex".to_string(),
                    revoked: false,
                },
            ],
        };
        assert!(validate_trust_config(&mixed_cfg).is_err());

        // [valid_key, revoked_bad_key] rejected eagerly (revoked keys must also be well-formed)
        let revoked_bad_cfg = TrustConfig {
            constitution_sha256: const_hash.to_string(),
            keys: vec![
                TrustKey {
                    id: "valid".to_string(),
                    public_hex: valid_pk.to_string(),
                    revoked: false,
                },
                TrustKey {
                    id: "revoked_bad".to_string(),
                    public_hex: "badbad".to_string(),
                    revoked: true,
                },
            ],
        };
        assert!(validate_trust_config(&revoked_bad_cfg).is_err());
    }

    #[test]
    fn test_verify_directory_entries_unlisted_rejection() {
        let temp_dir = std::env::temp_dir().join(format!("pai_test_walk_{}", std::process::id()));
        let _ = fs::remove_dir_all(&temp_dir);
        fs::create_dir_all(&temp_dir).unwrap();

        fs::write(temp_dir.join("file1.txt"), b"content1").unwrap();
        fs::write(temp_dir.join("file2.txt"), b"content2").unwrap();

        let mut listed = std::collections::BTreeSet::new();
        listed.insert("file1.txt".to_string());
        // file2.txt is not listed -> must error
        let res = verify_directory_entries(&temp_dir, &temp_dir, &listed);
        assert!(res.is_err(), "Unlisted file must be rejected");

        listed.insert("file2.txt".to_string());
        let res2 = verify_directory_entries(&temp_dir, &temp_dir, &listed);
        assert!(res2.is_ok(), "All listed files must pass");

        let _ = fs::remove_dir_all(&temp_dir);
    }

    fn make_test_trust_config() -> TrustConfig {
        TrustConfig {
            constitution_sha256: "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
                .to_string(),
            keys: vec![TrustKey {
                id: "k1".to_string(),
                public_hex: "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
                    .to_string(),
                revoked: false,
            }],
        }
    }

    #[test]
    fn test_verify_release_rejects_oversized_signature() {
        let temp_dir =
            std::env::temp_dir().join(format!("pai_test_oversized_sig_{}", std::process::id()));
        let _ = fs::remove_dir_all(&temp_dir);
        fs::create_dir_all(&temp_dir).unwrap();

        fs::write(temp_dir.join(MANIFEST), b"{}").unwrap();
        fs::write(
            temp_dir.join(SIGNATURE),
            vec![b'a'; MAX_SIGNATURE_BYTES + 1],
        )
        .unwrap();

        let trust = make_test_trust_config();
        let err = verify_release(&temp_dir, &trust, "pai-core", false, None).unwrap_err();
        assert!(
            err.0.contains("signature too large"),
            "unexpected error: {}",
            err.0
        );

        let _ = fs::remove_dir_all(&temp_dir);
    }

    #[test]
    fn test_verify_release_rejects_oversized_manifest() {
        let temp_dir = std::env::temp_dir().join(format!(
            "pai_test_oversized_manifest_{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&temp_dir);
        fs::create_dir_all(&temp_dir).unwrap();

        fs::write(temp_dir.join(MANIFEST), vec![b' '; MAX_MANIFEST_BYTES + 1]).unwrap();
        fs::write(temp_dir.join(SIGNATURE), [0u8; 64]).unwrap();

        let trust = make_test_trust_config();
        let err = verify_release(&temp_dir, &trust, "pai-core", false, None).unwrap_err();
        assert!(
            err.0.contains("manifest too large"),
            "unexpected error: {}",
            err.0
        );

        let _ = fs::remove_dir_all(&temp_dir);
    }

    #[cfg(unix)]
    #[test]
    fn test_verify_release_rejects_symlinked_manifest_and_signature() {
        use std::os::unix::fs::symlink;

        let base_dir =
            std::env::temp_dir().join(format!("pai_test_symlink_meta_{}", std::process::id()));
        let _ = fs::remove_dir_all(&base_dir);
        let rel_manifest_link = base_dir.join("rel_manifest_link");
        let rel_sig_link = base_dir.join("rel_sig_link");
        fs::create_dir_all(&rel_manifest_link).unwrap();
        fs::create_dir_all(&rel_sig_link).unwrap();

        let outside_manifest = base_dir.join("outside_manifest.json");
        let outside_sig = base_dir.join("outside_manifest.sig");
        fs::write(&outside_manifest, b"{}").unwrap();
        fs::write(&outside_sig, [0u8; 64]).unwrap();

        symlink(&outside_manifest, rel_manifest_link.join(MANIFEST)).unwrap();
        fs::write(rel_manifest_link.join(SIGNATURE), [0u8; 64]).unwrap();

        fs::write(rel_sig_link.join(MANIFEST), b"{}").unwrap();
        symlink(&outside_sig, rel_sig_link.join(SIGNATURE)).unwrap();

        let trust = make_test_trust_config();

        let err_m =
            verify_release(&rel_manifest_link, &trust, "pai-core", false, None).unwrap_err();
        assert!(
            err_m.0.contains("symlink"),
            "expected symlink error for manifest, got: {}",
            err_m.0
        );

        let err_s = verify_release(&rel_sig_link, &trust, "pai-core", false, None).unwrap_err();
        assert!(
            err_s.0.contains("symlink"),
            "expected symlink error for signature, got: {}",
            err_s.0
        );

        let _ = fs::remove_dir_all(&base_dir);
    }
}
