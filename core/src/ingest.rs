//! Safe Ingestion & Output Sanitization Module (Phase 2 Slice 1, ADR-011)
//!
//! Pure safe Rust (`#![forbid(unsafe_code)]`) implementation of the string-level
//! PAI safe-ingestion, secret-scanning, terminal/text/header sanitization, and
//! nonce-envelope primitives (`get_ingest_limits`, `is_secret_file`, `is_junk_dir`,
//! `scan_secret_content`, `sanitize_terminal_output`, `sanitize_text_content`,
//! `sanitize_header`, `defang_envelope_markers`, `wrap_untrusted_envelope`),
//! verified against `research/conformance/ingest_vectors.json` and multi-seed
//! differential fuzzing against `research/ingest.py`.
//!
//! Scope note (Phase 2 Slice 5): Pure safe Rust implementation of filesystem traversal,
//! path/symlink boundary checks, quotas, secrets hygiene, and capped rejection tracking
//! (`ingest_file`, `ingest_folder`), with shadow parity against `research/ingest.py`.

#![forbid(unsafe_code)]

use serde::{Deserialize, Serialize};
use std::io::Read;
use std::path::{Path, PathBuf};

pub const DEFAULT_MAX_FILE_SIZE: usize = 1_048_576;
pub const DEFAULT_MAX_TOTAL_BYTES: usize = 10_485_760;
pub const DEFAULT_MAX_FILE_COUNT: usize = 500;
pub const DEFAULT_MAX_DEPTH: usize = 10;
pub const DEFAULT_MAX_LINE_LENGTH: usize = 4_096;
pub const DEFAULT_MAX_REJECTIONS_PER_REASON: usize = 20;
pub const DEFAULT_MAX_TOTAL_REJECTIONS: usize = 500;

pub const DEFAULT_SECRET_DENY_PATTERNS: &[&str] = &[
    ".env",
    ".env.*",
    "*.pem",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    "*.key",
    "*.pfx",
    "*.pkcs12",
    "*.p12",
    "*.jks",
    "*.kdbx",
    "credentials.json",
    "service_account*.json",
    "service-account*.json",
    "service-account.json",
    ".kube/config",
    "docker/config.json",
    ".docker/config.json",
    ".npmrc",
    ".netrc",
    ".git-credentials",
    ".pypirc",
    ".htpasswd",
    "*.tfstate",
    "*.tfstate.*",
    "terraform.tfstate*",
    "credentials",
    "config.json",
    "secrets.yaml",
    "secrets.yml",
    "secrets.json",
    "token.txt",
    "*.enc",
];

pub const DEFAULT_SENSITIVE_DIRS: &[&str] =
    &[".aws", ".ssh", ".gnupg", ".docker", "docker", ".kube"];

pub const DEFAULT_JUNK_DIR_PATTERNS: &[&str] = &[
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "dist",
    "build",
    ".tox",
    ".idea",
    ".vscode",
    "target",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".coverage",
    "htmlcov",
];

pub const UNTRUSTED_BEGIN_MARKER: &str = "--- UNTRUSTED DATA BEGIN ---";
pub const UNTRUSTED_END_MARKER: &str = "--- UNTRUSTED DATA END ---";

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct IngestLimits {
    pub max_file_size_bytes: usize,
    pub max_total_bytes: usize,
    pub max_file_count: usize,
    pub max_depth: usize,
    pub max_line_length: usize,
    pub max_rejections_per_reason: usize,
    pub max_total_rejections: usize,
    pub secret_deny_patterns: Vec<String>,
    pub sensitive_dirs: Vec<String>,
    pub junk_dir_patterns: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct IngestedItem {
    pub path: String,
    pub kind: String,
    pub text: String,
    pub truncated: bool,
    pub sha256: String,
    pub bytes_read: usize,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct IngestionRejection {
    pub path: String,
    pub reason_code: String,
    pub message: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct FolderIngestLimits {
    pub max_file_size_bytes: usize,
    pub max_total_bytes: usize,
    pub max_file_count: usize,
    pub max_depth: usize,
    pub max_line_length: usize,
    pub include_junk: bool,
    pub max_rejections_per_reason: usize,
    pub max_total_rejections: usize,
    pub secret_deny_patterns: Vec<String>,
    pub junk_dir_patterns: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct IngestionReport {
    pub root: String,
    pub items: Vec<IngestedItem>,
    pub rejections: Vec<IngestionRejection>,
    pub rejection_counts: std::collections::BTreeMap<String, usize>,
    pub rejections_capped: bool,
    pub total_bytes: usize,
    pub total_files: usize,
    pub limits: FolderIngestLimits,
}

pub fn get_ingest_limits() -> IngestLimits {
    IngestLimits {
        max_file_size_bytes: DEFAULT_MAX_FILE_SIZE,
        max_total_bytes: DEFAULT_MAX_TOTAL_BYTES,
        max_file_count: DEFAULT_MAX_FILE_COUNT,
        max_depth: DEFAULT_MAX_DEPTH,
        max_line_length: DEFAULT_MAX_LINE_LENGTH,
        max_rejections_per_reason: DEFAULT_MAX_REJECTIONS_PER_REASON,
        max_total_rejections: DEFAULT_MAX_TOTAL_REJECTIONS,
        secret_deny_patterns: DEFAULT_SECRET_DENY_PATTERNS
            .iter()
            .map(|s| (*s).to_string())
            .collect(),
        sensitive_dirs: DEFAULT_SENSITIVE_DIRS
            .iter()
            .map(|s| (*s).to_string())
            .collect(),
        junk_dir_patterns: DEFAULT_JUNK_DIR_PATTERNS
            .iter()
            .map(|s| (*s).to_string())
            .collect(),
    }
}

/// Glob matcher supporting `*` and `?` wildcard characters (matching Python `fnmatch.fnmatch` on lowercase strings).
fn fnmatch_simple(text: &str, pat: &str) -> bool {
    let t: Vec<char> = text.chars().collect();
    let p: Vec<char> = pat.chars().collect();
    let mut ti = 0usize;
    let mut pi = 0usize;
    let mut star_pi: Option<usize> = None;
    let mut star_ti = 0usize;

    while ti < t.len() {
        if pi < p.len() && p[pi] == '*' {
            star_pi = Some(pi);
            pi += 1;
            star_ti = ti;
        } else if pi < p.len() && (p[pi] == '?' || p[pi] == t[ti]) {
            ti += 1;
            pi += 1;
        } else if let Some(spi) = star_pi {
            pi = spi + 1;
            star_ti += 1;
            ti = star_ti;
        } else {
            return false;
        }
    }

    while pi < p.len() && p[pi] == '*' {
        pi += 1;
    }

    pi == p.len()
}

/// Returns `true` if filename or path matches any pattern in the provided or default secret deny list.
pub fn is_secret_file_with_patterns(file_path: &str, deny_patterns: Option<&[String]>) -> bool {
    let norm = file_path.replace('\\', "/").to_lowercase();
    let base = norm.rsplit('/').next().unwrap_or("");
    let parts: Vec<&str> = norm.split('/').filter(|p| !p.is_empty()).collect();

    if parts.len() > 1 {
        for part in &parts[..parts.len() - 1] {
            if DEFAULT_SENSITIVE_DIRS.contains(part) {
                return true;
            }
        }
    }

    if let Some(custom) = deny_patterns {
        for pat in custom {
            let pat_lower = pat.to_lowercase();
            if fnmatch_simple(base, &pat_lower) {
                return true;
            }
            if pat_lower.contains('/') {
                let slash_pat = format!("/{}", pat_lower);
                let wild_pat = format!("*{}*", pat_lower);
                if norm == pat_lower
                    || norm.ends_with(&slash_pat)
                    || fnmatch_simple(&norm, &wild_pat)
                {
                    return true;
                }
            }
        }
    } else {
        for pat in DEFAULT_SECRET_DENY_PATTERNS {
            let pat_lower = pat.to_lowercase();
            if fnmatch_simple(base, &pat_lower) {
                return true;
            }
            if pat_lower.contains('/') {
                let slash_pat = format!("/{}", pat_lower);
                let wild_pat = format!("*{}*", pat_lower);
                if norm == pat_lower
                    || norm.ends_with(&slash_pat)
                    || fnmatch_simple(&norm, &wild_pat)
                {
                    return true;
                }
            }
        }
    }

    false
}

/// Returns `true` if filename or path matches any pattern in the default secret deny list or sensitive directories.
pub fn is_secret_file(file_path: &str) -> bool {
    is_secret_file_with_patterns(file_path, None)
}

/// Returns `true` if `dirname` matches any junk directory pattern (custom or default).
pub fn is_junk_dir_with_patterns(dirname: &str, junk_patterns: Option<&[String]>) -> bool {
    let norm = dirname.replace('\\', "/");
    let trimmed = norm.trim_end_matches('/');
    let base = trimmed.rsplit('/').next().unwrap_or("").to_lowercase();
    if let Some(custom) = junk_patterns {
        for pat in custom {
            if fnmatch_simple(&base, &pat.to_lowercase()) {
                return true;
            }
        }
    } else {
        for pat in DEFAULT_JUNK_DIR_PATTERNS {
            if fnmatch_simple(&base, &pat.to_lowercase()) {
                return true;
            }
        }
    }
    false
}

/// Returns `true` if `dirname` matches any default junk directory pattern.
pub fn is_junk_dir(dirname: &str) -> bool {
    is_junk_dir_with_patterns(dirname, None)
}

/// Matches Python Unicode `\s` and `str.strip()` whitespace characters (Unicode `White_Space` plus C0 separators `\x1c`..=`\x1f`).
fn is_python_space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\x1c'..='\x1f')
}

fn is_c0_control_char(c: char) -> bool {
    let code = c as u32;
    matches!(code, 0x00..=0x08 | 0x0B | 0x0C | 0x0E..=0x1F | 0x7F)
}

fn is_c1_control_char(c: char) -> bool {
    let code = c as u32;
    (0x80..=0x9F).contains(&code)
}

fn is_bidi_control_char(c: char) -> bool {
    let code = c as u32;
    matches!(
        code,
        0x061C | 0x200E | 0x200F | 0x202A..=0x202E | 0x2066..=0x2069
    )
}

fn strip_osc_sequences(input: &str) -> String {
    let chars: Vec<char> = input.chars().collect();
    let mut out = String::with_capacity(input.len());
    let mut i = 0usize;

    while i < chars.len() {
        let is_7bit_osc = chars[i] == '\x1b' && i + 1 < chars.len() && chars[i + 1] == ']';
        let is_8bit_osc = chars[i] == '\u{009d}';
        if is_7bit_osc || is_8bit_osc {
            i += if is_7bit_osc { 2 } else { 1 };
            while i < chars.len() && !matches!(chars[i], '\x07' | '\x1b' | '\u{009c}' | '\r' | '\n')
            {
                i += 1;
            }
            if i < chars.len() {
                if chars[i] == '\x07' || chars[i] == '\u{009c}' {
                    i += 1;
                } else if chars[i] == '\x1b' && i + 1 < chars.len() && chars[i + 1] == '\\' {
                    i += 2;
                }
            }
        } else {
            out.push(chars[i]);
            i += 1;
        }
    }

    out
}

fn strip_csi_sequences(input: &str) -> String {
    let chars: Vec<char> = input.chars().collect();
    let mut out = String::with_capacity(input.len());
    let mut i = 0usize;

    while i < chars.len() {
        let is_7bit_csi = chars[i] == '\x1b' && i + 1 < chars.len() && chars[i + 1] == '[';
        let is_8bit_csi = chars[i] == '\u{009b}';
        if is_7bit_csi || is_8bit_csi {
            let prefix_len = if is_7bit_csi { 2 } else { 1 };
            let mut j = i + prefix_len;
            while j < chars.len() && ('0'..='?').contains(&chars[j]) {
                j += 1;
            }
            while j < chars.len() && (' '..='/').contains(&chars[j]) {
                j += 1;
            }
            if j < chars.len() && ('@'..='~').contains(&chars[j]) {
                i = j + 1;
                continue;
            }
        }
        out.push(chars[i]);
        i += 1;
    }

    out
}

fn strip_generic_esc_sequences(input: &str) -> String {
    let chars: Vec<char> = input.chars().collect();
    let mut out = String::with_capacity(input.len());
    let mut i = 0usize;

    while i < chars.len() {
        if chars[i] == '\x1b' && i + 1 < chars.len() && ('@'..='~').contains(&chars[i + 1]) {
            i += 2;
        } else {
            out.push(chars[i]);
            i += 1;
        }
    }

    out
}

/// Sanitizes text intended for terminal display (model outputs, file paths, diagnostic text).
pub fn sanitize_terminal_output(text: &str) -> String {
    if text.is_empty() {
        return String::new();
    }
    let normalized = text.replace("\r\n", "\n").replace('\r', "\n");
    let after_osc = strip_osc_sequences(&normalized);
    let after_csi = strip_csi_sequences(&after_osc);
    let after_esc = strip_generic_esc_sequences(&after_csi);

    after_esc
        .chars()
        .filter(|&c| !is_c0_control_char(c) && !is_c1_control_char(c) && !is_bidi_control_char(c))
        .collect()
}

/// Normalizes UTF-8 text content, strips C0 controls (except `\n` and `\t`), and truncates long lines.
pub fn sanitize_text_content(raw_utf8: &str, max_line_length: usize) -> String {
    let normalized = raw_utf8.replace("\r\n", "\n").replace('\r', "\n");
    let clean: String = normalized
        .chars()
        .filter(|&c| !is_c0_control_char(c))
        .collect();

    let mut capped_lines: Vec<String> = Vec::new();
    for line in clean.split('\n') {
        let char_count = line.chars().count();
        if char_count > max_line_length {
            let prefix: String = line.chars().take(max_line_length).collect();
            capped_lines.push(format!("{} [TRUNCATED_LINE]", prefix));
        } else {
            capped_lines.push(line.to_string());
        }
    }
    capped_lines.join("\n")
}

/// Replaces `---\s*UNTRUSTED DATA (BEGIN|END).*?---` occurrences with `[STRIPPED_MARKER]` using character-safe indexing.
fn replace_untrusted_marker_variations(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let begin_kw: &[char] = &[
        'U', 'N', 'T', 'R', 'U', 'S', 'T', 'E', 'D', ' ', 'D', 'A', 'T', 'A', ' ', 'B', 'E', 'G',
        'I', 'N',
    ];
    let end_kw: &[char] = &[
        'U', 'N', 'T', 'R', 'U', 'S', 'T', 'E', 'D', ' ', 'D', 'A', 'T', 'A', ' ', 'E', 'N', 'D',
    ];
    let mut out = String::with_capacity(text.len());
    let mut i = 0usize;

    while i < chars.len() {
        if i + 3 <= chars.len() && chars[i] == '-' && chars[i + 1] == '-' && chars[i + 2] == '-' {
            let mut k = i + 3;
            while k < chars.len() && is_python_space(chars[k]) {
                k += 1;
            }
            let kw_end =
                if k + begin_kw.len() <= chars.len() && &chars[k..k + begin_kw.len()] == begin_kw {
                    Some(k + begin_kw.len())
                } else if k + end_kw.len() <= chars.len() && &chars[k..k + end_kw.len()] == end_kw {
                    Some(k + end_kw.len())
                } else {
                    None
                };

            if let Some(mut m) = kw_end {
                let mut found_end: Option<usize> = None;
                while m < chars.len() && chars[m] != '\n' {
                    if m + 3 <= chars.len()
                        && chars[m] == '-'
                        && chars[m + 1] == '-'
                        && chars[m + 2] == '-'
                    {
                        found_end = Some(m + 3);
                        break;
                    }
                    m += 1;
                }
                if let Some(next_i) = found_end {
                    out.push_str("[STRIPPED_MARKER]");
                    i = next_i;
                    continue;
                }
            }
        }
        out.push(chars[i]);
        i += 1;
    }

    out
}

/// Sanitizes header/path string: replaces newlines with spaces, strips C0 controls, and defangs markers.
pub fn sanitize_header(header: &str) -> String {
    let h = header.replace("\r\n", " ").replace(['\r', '\n'], " ");
    let h_clean: String = h.chars().filter(|&c| !is_c0_control_char(c)).collect();
    let h_defanged = replace_untrusted_marker_variations(&h_clean)
        .replace(UNTRUSTED_BEGIN_MARKER, "[STRIPPED_MARKER]")
        .replace(UNTRUSTED_END_MARKER, "[STRIPPED_MARKER]");
    h_defanged.trim_matches(is_python_space).to_string()
}

/// Replaces embedded envelope markers and nonce occurrences to prevent delimiter hijacking.
pub fn defang_envelope_markers(text: &str, nonce: Option<&str>) -> String {
    let s1 = text
        .replace(UNTRUSTED_BEGIN_MARKER, "[STRIPPED_MARKER]")
        .replace(UNTRUSTED_END_MARKER, "[STRIPPED_MARKER]");
    let mut sanitized = replace_untrusted_marker_variations(&s1);
    if let Some(n) = nonce {
        if !n.is_empty() {
            let bracketed = format!("[{}]", n);
            sanitized = sanitized.replace(&bracketed, "[STRIPPED_NONCE]");
            sanitized = sanitized.replace(n, "[STRIPPED_NONCE]");
        }
    }
    sanitized
}

/// Wraps content inside standardized UNTRUSTED DATA envelope with marker defanging and nonce protection.
pub fn wrap_untrusted_envelope(content: &str, header: Option<&str>, nonce: &str) -> String {
    let begin_marker = format!("--- UNTRUSTED DATA BEGIN [{}] ---", nonce);
    let end_marker = format!("--- UNTRUSTED DATA END [{}] ---", nonce);
    let clean_body = defang_envelope_markers(content, Some(nonce));

    let mut lines = vec![begin_marker];
    if let Some(h) = header {
        if !h.is_empty() {
            let clean_header = defang_envelope_markers(&sanitize_header(h), Some(nonce));
            lines.push(format!("Source: {}", clean_header));
        }
    }
    lines.push(clean_body);
    lines.push(end_marker);
    lines.join("\n")
}

// -----------------------------------------------------------------------------
// Content-Based Secret Scanner (`scan_secret_content`)
// -----------------------------------------------------------------------------

const CRED_CORE_KEYS: &[&str] = &[
    "password",
    "passwd",
    "pwd",
    "api_key",
    "apikey",
    "secret_key",
    "secret_access_key",
    "aws_secret",
    "access_token",
    "auth_token",
    "refresh_token",
    "private_key",
    "client_secret",
    "app_secret",
    "jwt_secret",
];

const NON_SECRET_KEY_SUFFIXES: &[&str] = &[
    "_hash",
    "_field",
    "_input",
    "_validator",
    "_policy",
    "_length",
    "_regex",
    "_pattern",
    "_error",
    "_label",
    "_prompt",
    "_header",
    "_name",
    "_path",
    "_file",
    "_type",
    "_column",
    "_form",
    "_widget",
    "_count",
    "_enabled",
    "_required",
];

const CONFIG_FILE_EXTENSIONS: &[&str] = &[
    ".env",
    ".ini",
    ".cfg",
    ".conf",
    ".yaml",
    ".yml",
    ".toml",
    ".properties",
];

const BENIGN_CREDENTIAL_VALUES: &[&str] = &[
    "none",
    "null",
    "true",
    "false",
    "changeme",
    "password",
    "secret",
    "apikey",
    "api_key",
    "your_api_key",
    "your-api-key",
    "your_password",
    "your-password",
    "your_secret",
    "your_token",
    "example",
    "dummy",
    "placeholder",
    "redacted",
    "todo",
    "fixme",
    "test",
    "testing",
    "mock",
    "sample",
    "default",
    "empty",
    "unknown",
    "unverified",
    "postgres",
    "admin",
    "guest",
    "root",
];

const BENIGN_CREDENTIAL_PREFIXES: &[&str] = &[
    "os.environ",
    "os.getenv",
    "environ.",
    "getenv(",
    "settings.",
    "config.",
    "args.",
    "self.",
    "cls.",
    "req.",
    "request.",
    "env.",
    "process.env",
    "std::env",
    "${",
    "$(",
    "%(",
    "{{",
    "your_",
    "your-",
    "example_",
    "example-",
    "dummy_",
    "placeholder_",
    "test_",
    "mock_",
    "user_input",
    "raw_",
    "hashed_",
    "input_",
];

/// Matches ASCII word bytes (`[A-Za-z0-9_]`), identical to Python `\w` / `\b` with `re.ASCII`.
#[inline]
fn is_word_byte(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_'
}

/// Returns `true` if the byte immediately before UTF-8 boundary `pos` is an ASCII word byte.
/// Because all multi-byte UTF-8 sequences consist exclusively of bytes `>= 0x80`, inspecting
/// `bytes[pos - 1]` is exact for ASCII `\b` boundaries.
#[inline]
fn is_word_before(bytes: &[u8], pos: usize) -> bool {
    pos > 0 && is_word_byte(bytes[pos - 1])
}

/// Returns `true` if the byte at UTF-8 boundary `pos` is an ASCII word byte.
#[inline]
fn is_word_at(bytes: &[u8], pos: usize) -> bool {
    pos < bytes.len() && is_word_byte(bytes[pos])
}

/// Fast ASCII subset of `is_python_space` (Unicode `White_Space` + C0 separators `\x1c`..=`\x1f`).
#[inline]
fn is_ascii_python_space(b: u8) -> bool {
    matches!(
        b,
        b' ' | b'\t' | b'\n' | b'\x0b' | b'\x0c' | b'\r' | 0x1c..=0x1f
    )
}

/// Returns `true` if the character immediately before UTF-8 boundary `pos` satisfies `is_python_space`.
#[inline]
fn prev_char_is_python_space(text: &str, pos: usize) -> bool {
    if pos == 0 {
        return false;
    }
    let b = text.as_bytes()[pos - 1];
    if b < 0x80 {
        is_ascii_python_space(b)
    } else {
        text[..pos].chars().next_back().is_some_and(is_python_space)
    }
}

/// If the character at UTF-8 boundary `pos` satisfies `is_python_space`, returns its UTF-8 byte length.
#[inline]
fn next_python_space_len(text: &str, pos: usize) -> Option<usize> {
    let bytes = text.as_bytes();
    if pos >= bytes.len() {
        return None;
    }
    let b = bytes[pos];
    if b < 0x80 {
        if is_ascii_python_space(b) {
            Some(1)
        } else {
            None
        }
    } else {
        let c = text[pos..].chars().next()?;
        if is_python_space(c) {
            Some(c.len_utf8())
        } else {
            None
        }
    }
}

fn has_pem_private_key(text: &str) -> bool {
    const SUFFIX: &str = "PRIVATE KEY-----";
    const PREFIX: &str = "-----BEGIN ";
    const KINDS: &[&str] = &["", "RSA ", "DSA ", "EC ", "OPENSSH ", "PGP ", "ENCRYPTED "];
    let mut search_start = 0usize;
    while let Some(rel) = text[search_start..].find(SUFFIX) {
        let pos = search_start + rel;
        search_start = pos + SUFFIX.len();
        let before = &text[..pos];
        for &kind in KINDS {
            if let Some(rest) = before.strip_suffix(kind) {
                if rest.ends_with(PREFIX) {
                    return true;
                }
            }
        }
    }
    false
}

fn has_aws_access_key(text: &str) -> bool {
    let bytes = text.as_bytes();
    if bytes.len() < 20 {
        return false;
    }
    for needle in ["AKIA", "ASIA"] {
        let mut search_start = 0usize;
        while let Some(rel) = text[search_start..].find(needle) {
            let pos = search_start + rel;
            search_start = pos + needle.len();
            if pos + 20 > bytes.len() || is_word_before(bytes, pos) {
                continue;
            }
            let tail_ok = bytes[pos + 4..pos + 20]
                .iter()
                .all(|&b| b.is_ascii_digit() || b.is_ascii_uppercase());
            if tail_ok && !is_word_at(bytes, pos + 20) {
                return true;
            }
        }
    }
    false
}

fn has_github_token(text: &str) -> bool {
    let bytes = text.as_bytes();
    // Check (ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}\b via a single "gh" literal scan
    let mut search_start = 0usize;
    while let Some(rel) = text[search_start..].find("gh") {
        let pos = search_start + rel;
        search_start = pos + 2;
        if pos + 40 <= bytes.len()
            && !is_word_before(bytes, pos)
            && matches!(bytes[pos + 2], b'p' | b'o' | b'u' | b's' | b'r')
            && bytes[pos + 3] == b'_'
        {
            let tail_ok = bytes[pos + 4..pos + 40]
                .iter()
                .all(|&b| b.is_ascii_alphanumeric());
            if tail_ok && !is_word_at(bytes, pos + 40) {
                return true;
            }
        }
    }
    // Check github_pat_[A-Za-z0-9_]{22,}\b
    const PAT_PREFIX: &str = "github_pat_";
    let mut search_start = 0usize;
    while let Some(rel) = text[search_start..].find(PAT_PREFIX) {
        let pos = search_start + rel;
        search_start = pos + PAT_PREFIX.len();
        if is_word_before(bytes, pos) {
            continue;
        }
        let mut j = pos + PAT_PREFIX.len();
        while j < bytes.len() && is_word_byte(bytes[j]) {
            j += 1;
        }
        if j - (pos + PAT_PREFIX.len()) >= 22 {
            return true;
        }
    }
    false
}

fn has_api_secret_key(text: &str) -> bool {
    let bytes = text.as_bytes();
    const PREFIXES: &[&[u8]] = &[b"proj-", b"ant-api03-", b""];
    let mut search_start = 0usize;
    while let Some(rel) = text[search_start..].find("sk-") {
        let pos = search_start + rel;
        search_start = pos + 3;
        if is_word_before(bytes, pos) {
            continue;
        }
        let after_sk = &bytes[pos + 3..];
        for prefix in PREFIXES {
            if !after_sk.starts_with(prefix) {
                continue;
            }
            let r = &after_sk[prefix.len()..];
            let mut j = 0usize;
            while j < r.len() && (r[j].is_ascii_alphanumeric() || r[j] == b'_' || r[j] == b'-') {
                j += 1;
            }
            // Backtrack over trailing '-' if needed so the match ends at an ASCII word boundary `\b`
            while j >= 20 {
                let end_is_word = is_word_byte(r[j - 1]);
                let next_is_word = j < r.len() && is_word_byte(r[j]);
                if end_is_word != next_is_word {
                    return true;
                }
                j -= 1;
            }
        }
    }
    false
}

fn has_slack_token(text: &str) -> bool {
    let bytes = text.as_bytes();
    let mut search_start = 0usize;
    while let Some(rel) = text[search_start..].find("xox") {
        let pos = search_start + rel;
        search_start = pos + 1;
        if is_word_before(bytes, pos) {
            continue;
        }
        if pos + 5 <= bytes.len()
            && matches!(bytes[pos + 3], b'b' | b'a' | b'p' | b'r' | b's')
            && bytes[pos + 4] == b'-'
        {
            let mut j = pos + 5;
            while j < bytes.len() && (bytes[j].is_ascii_alphanumeric() || bytes[j] == b'-') {
                j += 1;
            }
            while j - (pos + 5) >= 10 {
                let end_is_word = is_word_byte(bytes[j - 1]);
                let next_is_word = j < bytes.len() && is_word_byte(bytes[j]);
                if end_is_word != next_is_word {
                    return true;
                }
                j -= 1;
            }
        }
    }
    false
}

fn has_google_api_key(text: &str) -> bool {
    let bytes = text.as_bytes();
    if bytes.len() < 39 {
        return false;
    }
    let mut search_start = 0usize;
    while let Some(rel) = text[search_start..].find("AIza") {
        let pos = search_start + rel;
        search_start = pos + 4;
        if pos + 39 > bytes.len() || is_word_before(bytes, pos) {
            continue;
        }
        let tail_ok = bytes[pos + 4..pos + 39]
            .iter()
            .all(|&b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-');
        if tail_ok {
            let end_is_word = is_word_byte(bytes[pos + 38]);
            let next_is_word = is_word_at(bytes, pos + 39);
            if end_is_word != next_is_word {
                return true;
            }
        }
    }
    false
}

fn is_non_secret_key_name(key_name: &str) -> bool {
    let k = key_name.trim_matches(is_python_space).to_lowercase();
    NON_SECRET_KEY_SUFFIXES.iter().any(|s| k.ends_with(s))
}

fn is_config_file_for_unquoted_secrets(file_path: Option<&str>) -> bool {
    let Some(fp) = file_path else {
        return true;
    };
    let norm = fp.replace('\\', "/").to_lowercase();
    let base = norm.rsplit('/').next().unwrap_or("");
    if base == ".env" || base.starts_with(".env.") {
        return true;
    }
    CONFIG_FILE_EXTENSIONS.iter().any(|ext| base.ends_with(ext))
}

fn is_benign_credential_rhs(raw_val: &str, min_len: usize) -> bool {
    let v = raw_val.trim_matches(is_python_space);
    if v.chars().count() < min_len {
        return true;
    }
    if v.contains(' ') || v.contains('\t') {
        return true;
    }
    let v_low = v.to_lowercase();
    if BENIGN_CREDENTIAL_VALUES.contains(&v_low.as_str()) {
        return true;
    }
    if BENIGN_CREDENTIAL_PREFIXES
        .iter()
        .any(|p| v_low.starts_with(p))
    {
        return true;
    }
    if v.starts_with('<') && v.ends_with('>') {
        return true;
    }
    if v_low
        .chars()
        .all(|c| matches!(c, '*' | 'x' | '.' | '-' | '_'))
    {
        return true;
    }
    false
}

fn is_ascii_identifier(s: &str) -> bool {
    let mut chars = s.chars();
    let Some(first) = chars.next() else {
        return false;
    };
    if !(first.is_ascii_alphabetic() || first == '_') {
        return false;
    }
    chars.all(|c| c.is_ascii_alphanumeric() || c == '_')
}

fn is_literal_like_unquoted_rhs(raw_val: &str) -> bool {
    if is_benign_credential_rhs(raw_val, 6) {
        return false;
    }
    let v = raw_val.trim_matches(is_python_space);
    let parts: Vec<&str> = v.split('.').collect();
    if parts.iter().all(|p| is_ascii_identifier(p)) && !v.chars().any(|c| c.is_ascii_digit()) {
        return false;
    }
    true
}

fn is_cred_key_part(key: &str) -> bool {
    let bytes = key.as_bytes();
    if bytes.is_empty() || !bytes.iter().all(|&b| is_word_byte(b)) {
        return false;
    }
    for &core in CRED_CORE_KEYS {
        let core_bytes = core.as_bytes();
        if bytes.len() < core_bytes.len() {
            continue;
        }
        for idx in 0..=bytes.len() - core_bytes.len() {
            let left_ok = idx == 0 || bytes[idx - 1] == b'_';
            if !left_ok {
                continue;
            }
            let end_idx = idx + core_bytes.len();
            let right_ok =
                end_idx == bytes.len() || (bytes[end_idx] == b'_' && end_idx + 1 < bytes.len());
            if right_ok && bytes[idx..end_idx].eq_ignore_ascii_case(core_bytes) {
                return true;
            }
        }
    }
    false
}

fn is_valid_db_scheme(scheme: &str) -> bool {
    const EXACT_SCHEMES: &[&str] = &[
        "postgres",
        "postgresql",
        "mysql",
        "mariadb",
        "mongodb",
        "mongodb+srv",
        "redis",
        "rediss",
        "amqp",
        "amqps",
        "mssql",
    ];
    if EXACT_SCHEMES.iter().any(|s| scheme.eq_ignore_ascii_case(s)) {
        return true;
    }
    const PLUS_PREFIXES: &[&str] = &["postgres+", "postgresql+", "mysql+", "mariadb+", "mssql+"];
    let bytes = scheme.as_bytes();
    for prefix in PLUS_PREFIXES {
        let p_bytes = prefix.as_bytes();
        if bytes.len() > p_bytes.len()
            && bytes[..p_bytes.len()].eq_ignore_ascii_case(p_bytes)
            && bytes[p_bytes.len()..].iter().all(|&b| is_word_byte(b))
        {
            return true;
        }
    }
    false
}

fn has_database_url_password(text: &str) -> bool {
    let bytes = text.as_bytes();
    if bytes.len() < 10 || !bytes.contains(&b'@') {
        return false;
    }
    let mut search_start = 0usize;
    while let Some(rel) = text[search_start..].find("://") {
        let sep_idx = search_start + rel;
        search_start = sep_idx + 3;

        // Fast line-scoped '@' check: a DB URL match cannot cross '\n'.
        let nl_pos = text[sep_idx + 3..].find('\n').map(|r| sep_idx + 3 + r);
        let line_end = nl_pos.unwrap_or(bytes.len());
        if !bytes[sep_idx + 3..line_end].contains(&b'@') {
            search_start = nl_pos.map_or(bytes.len(), |n| n + 1);
            continue;
        }

        // Walk backwards from `sep_idx` over `[A-Za-z0-9_]` to find candidate scheme starts.
        let mut s1 = sep_idx;
        while s1 > 0 && is_word_byte(bytes[s1 - 1]) {
            s1 -= 1;
        }
        let mut scheme_matched = false;
        if s1 > 0 && bytes[s1 - 1] == b'+' {
            let mut s2 = s1 - 1;
            while s2 > 0 && is_word_byte(bytes[s2 - 1]) {
                s2 -= 1;
            }
            if s2 < s1 - 1 && !is_word_before(bytes, s2) && is_valid_db_scheme(&text[s2..sep_idx]) {
                scheme_matched = true;
            }
        }
        if !scheme_matched
            && s1 < sep_idx
            && !is_word_before(bytes, s1)
            && is_valid_db_scheme(&text[s1..sep_idx])
        {
            scheme_matched = true;
        }
        if !scheme_matched {
            continue;
        }

        // Parse user: `[^/\s:@\"']*:`
        let mut u = sep_idx + 3;
        while u < bytes.len() {
            let b = bytes[u];
            if b < 0x80 {
                if matches!(b, b'/' | b':' | b'@' | b'"' | b'\'') || is_ascii_python_space(b) {
                    break;
                }
                u += 1;
            } else {
                let c = text[u..].chars().next().unwrap();
                if is_python_space(c) {
                    break;
                }
                u += c.len_utf8();
            }
        }
        if u >= bytes.len() || bytes[u] != b':' {
            continue;
        }

        // Parse pw: `[^/\s@\"']{4,}@`
        let pw_start = u + 1;
        let mut p = pw_start;
        let mut pw_chars = 0usize;
        while p < bytes.len() {
            let b = bytes[p];
            if b < 0x80 {
                if matches!(b, b'/' | b'@' | b'"' | b'\'') || is_ascii_python_space(b) {
                    break;
                }
                p += 1;
                pw_chars += 1;
            } else {
                let c = text[p..].chars().next().unwrap();
                if is_python_space(c) {
                    break;
                }
                p += c.len_utf8();
                pw_chars += 1;
            }
        }
        if p >= bytes.len() || bytes[p] != b'@' || pw_chars < 4 {
            continue;
        }

        // Parse host: `[^/\s\"']+`
        let host_start = p + 1;
        if host_start < bytes.len() {
            let b = bytes[host_start];
            let host_ok = if b < 0x80 {
                !matches!(b, b'/' | b'"' | b'\'') && !is_ascii_python_space(b)
            } else {
                text[host_start..]
                    .chars()
                    .next()
                    .is_some_and(|c| !is_python_space(c))
            };
            if host_ok && !is_benign_credential_rhs(&text[pw_start..p], 4) {
                return true;
            }
        }
    }
    false
}

fn has_quoted_inline_credential(text: &str) -> bool {
    let bytes = text.as_bytes();
    let mut i = 0usize;
    while i < bytes.len() {
        let boundary_ok = if i == 0 {
            true
        } else {
            let prev = bytes[i - 1];
            if prev < 0x80 {
                matches!(prev, b',' | b'{') || is_ascii_python_space(prev)
            } else {
                prev_char_is_python_space(text, i)
            }
        };
        if boundary_ok {
            let mut j = i;
            // Optional `export\s+`
            if j + 7 <= bytes.len() && bytes[j..j + 6].eq_ignore_ascii_case(b"export") {
                if let Some(sp_len) = next_python_space_len(text, j + 6) {
                    j += 6 + sp_len;
                    while let Some(len) = next_python_space_len(text, j) {
                        j += len;
                    }
                }
            }
            // Optional opening quote around key
            if j < bytes.len() && matches!(bytes[j], b'"' | b'\'') {
                j += 1;
            }
            let key_start = j;
            while j < bytes.len() && is_word_byte(bytes[j]) {
                j += 1;
            }
            let key = &text[key_start..j];
            if is_cred_key_part(key) {
                if j < bytes.len() && matches!(bytes[j], b'"' | b'\'') {
                    j += 1;
                }
                while j < bytes.len() && matches!(bytes[j], b' ' | b'\t') {
                    j += 1;
                }
                if j < bytes.len() && matches!(bytes[j], b'=' | b':') {
                    j += 1;
                    while j < bytes.len() && matches!(bytes[j], b' ' | b'\t') {
                        j += 1;
                    }
                    if j < bytes.len() && matches!(bytes[j], b'"' | b'\'') {
                        j += 1;
                        let val_start = j;
                        let mut val_chars = 0usize;
                        while j < bytes.len() {
                            let b = bytes[j];
                            if b < 0x80 {
                                if matches!(b, b'"' | b'\'' | b'\r' | b'\n') {
                                    break;
                                }
                                j += 1;
                                val_chars += 1;
                            } else {
                                let c = text[j..].chars().next().unwrap();
                                j += c.len_utf8();
                                val_chars += 1;
                            }
                        }
                        if j < bytes.len() && matches!(bytes[j], b'"' | b'\'') && val_chars >= 6 {
                            let val = &text[val_start..j];
                            if !is_non_secret_key_name(key) && !is_benign_credential_rhs(val, 6) {
                                return true;
                            }
                        }
                    }
                }
            }
        }
        let b = bytes[i];
        if b < 0x80 {
            i += 1;
        } else {
            i += text[i..].chars().next().map_or(1, char::len_utf8);
        }
    }
    false
}

fn has_unquoted_inline_credential(text: &str) -> bool {
    let mut lines = text.split('\n').peekable();
    while let Some(raw_line) = lines.next() {
        let line = if lines.peek().is_some() {
            raw_line.strip_suffix('\r').unwrap_or(raw_line)
        } else {
            raw_line
        };
        let bytes = line.as_bytes();
        let mut idx = 0usize;
        while idx < bytes.len() && matches!(bytes[idx], b' ' | b'\t') {
            idx += 1;
        }
        if idx + 7 <= bytes.len()
            && bytes[idx..idx + 6].eq_ignore_ascii_case(b"export")
            && matches!(bytes[idx + 6], b' ' | b'\t')
        {
            idx += 6;
            while idx < bytes.len() && matches!(bytes[idx], b' ' | b'\t') {
                idx += 1;
            }
        }
        let key_start = idx;
        while idx < bytes.len() && is_word_byte(bytes[idx]) {
            idx += 1;
        }
        if idx == key_start {
            continue;
        }
        let key = &line[key_start..idx];
        if !is_cred_key_part(key) {
            continue;
        }
        while idx < bytes.len() && matches!(bytes[idx], b' ' | b'\t') {
            idx += 1;
        }
        if idx >= bytes.len() || !matches!(bytes[idx], b'=' | b':') {
            continue;
        }
        idx += 1;
        while idx < bytes.len() && matches!(bytes[idx], b' ' | b'\t') {
            idx += 1;
        }
        let val_start = idx;
        let mut val_chars = 0usize;
        while idx < bytes.len() {
            let b = bytes[idx];
            if b < 0x80 {
                if is_ascii_python_space(b)
                    || matches!(
                        b,
                        b'#' | b'"'
                            | b'\''
                            | b'\r'
                            | b'\n'
                            | b'('
                            | b')'
                            | b';'
                            | b','
                            | b'['
                            | b']'
                            | b'{'
                            | b'}'
                    )
                {
                    break;
                }
                idx += 1;
                val_chars += 1;
            } else {
                let c = line[idx..].chars().next().unwrap();
                if is_python_space(c) {
                    break;
                }
                idx += c.len_utf8();
                val_chars += 1;
            }
        }
        if val_chars < 6 {
            continue;
        }
        let val = &line[val_start..idx];
        while idx < bytes.len() && matches!(bytes[idx], b' ' | b'\t') {
            idx += 1;
        }
        if idx < bytes.len() && (bytes[idx] != b'#' || bytes[idx..].contains(&b'\r')) {
            continue;
        }
        if !is_non_secret_key_name(key) && is_literal_like_unquoted_rhs(val) {
            return true;
        }
    }
    false
}

type ByteRangeList = Vec<(usize, usize)>;

/// Sorts and merges overlapping or adjacent `(start, end)` byte-slice line ranges.
fn merge_line_ranges(mut ranges: ByteRangeList) -> ByteRangeList {
    if ranges.len() <= 1 {
        return ranges;
    }
    ranges.sort_unstable();
    let mut merged = Vec::with_capacity(ranges.len());
    merged.push(ranges[0]);
    for (start, end) in ranges.into_iter().skip(1) {
        let last = merged.last_mut().unwrap();
        if start <= last.1 {
            if end > last.1 {
                last.1 = end;
            }
        } else {
            merged.push((start, end));
        }
    }
    merged
}

/// Locates occurrences of core credential keywords in `text_lower` (which is ASCII-lowercased and
/// therefore 1:1 byte-aligned with `text`) and returns merged bounded line slices for quoted
/// (current line plus one preceding line for `export\n`) and unquoted (current line only) scanning.
fn find_credential_line_ranges(
    text: &str,
    text_lower: &str,
    matched_keywords: &[&str],
    include_unquoted: bool,
) -> (ByteRangeList, ByteRangeList) {
    let mut quoted_ranges = Vec::new();
    let mut unquoted_ranges = Vec::new();
    let text_len = text.len();

    for &kw in matched_keywords {
        let kw_len = kw.len();
        let mut search_start = 0usize;
        while let Some(rel) = text_lower[search_start..].find(kw) {
            let pos = search_start + rel;
            let cur_line_start = text[..pos].rfind('\n').map_or(0, |idx| idx + 1);
            let prev_line_start = if cur_line_start > 0 {
                text[..cur_line_start - 1]
                    .rfind('\n')
                    .map_or(0, |idx| idx + 1)
            } else {
                0
            };
            let line_end = text[pos + kw_len..]
                .find('\n')
                .map_or(text_len, |rel_nl| pos + kw_len + rel_nl + 1);
            quoted_ranges.push((prev_line_start, line_end));
            if include_unquoted {
                unquoted_ranges.push((cur_line_start, line_end));
            }
            search_start = pos + kw_len;
        }
    }

    (
        merge_line_ranges(quoted_ranges),
        merge_line_ranges(unquoted_ranges),
    )
}

/// Scans text content for embedded high-confidence credential/private-key patterns.
/// Returns the pattern label if a match is found, or `None` if clean.
pub fn scan_secret_content(text: &str, file_path: Option<&str>) -> Option<&'static str> {
    if text.is_empty() {
        return None;
    }
    if has_pem_private_key(text) {
        return Some("pem_private_key");
    }
    if has_aws_access_key(text) {
        return Some("aws_access_key");
    }
    if has_github_token(text) {
        return Some("github_token");
    }
    if has_api_secret_key(text) {
        return Some("api_secret_key");
    }
    if has_slack_token(text) {
        return Some("slack_token");
    }
    if has_google_api_key(text) {
        return Some("google_api_key");
    }
    if has_database_url_password(text) {
        return Some("database_url_password");
    }
    // ASCII lowercasing preserves 1:1 byte offsets even when multi-byte Unicode
    // characters (e.g. U+0130 'İ' or U+017F 'ſ') precede a credential.
    // Group the 15 core keywords by shared substrings so clean files only run 6 fast scans.
    const KEYWORD_GROUPS: &[(&str, &[&str])] = &[
        (
            "secret",
            &[
                "secret_key",
                "secret_access_key",
                "aws_secret",
                "client_secret",
                "app_secret",
                "jwt_secret",
            ],
        ),
        ("_token", &["access_token", "auth_token", "refresh_token"]),
        ("api", &["api_key", "apikey"]),
        ("pass", &["password", "passwd"]),
        ("pwd", &["pwd"]),
        ("private_key", &["private_key"]),
    ];
    let text_lower = text.to_ascii_lowercase();
    let mut matched_keywords: [&str; 15] = [""; 15];
    let mut matched_count = 0usize;
    for &(gate, group) in KEYWORD_GROUPS {
        if text_lower.contains(gate) {
            for &kw in group {
                if kw == gate || text_lower.contains(kw) {
                    matched_keywords[matched_count] = kw;
                    matched_count += 1;
                }
            }
        }
    }
    if matched_count == 0 {
        return None;
    }
    let check_unquoted = is_config_file_for_unquoted_secrets(file_path);
    let (quoted_ranges, unquoted_ranges) = find_credential_line_ranges(
        text,
        &text_lower,
        &matched_keywords[..matched_count],
        check_unquoted,
    );
    for (start, end) in quoted_ranges {
        if has_quoted_inline_credential(&text[start..end]) {
            return Some("inline_secret_assignment");
        }
    }
    if check_unquoted {
        for (start, end) in unquoted_ranges {
            if has_unquoted_inline_credential(&text[start..end]) {
                return Some("inline_secret_assignment");
            }
        }
    }
    None
}

#[cfg(unix)]
fn get_file_mode(m: &std::fs::Metadata) -> u32 {
    use std::os::unix::fs::MetadataExt;
    m.mode()
}

#[cfg(not(unix))]
fn get_file_mode(m: &std::fs::Metadata) -> u32 {
    if m.is_dir() {
        0o040777
    } else {
        0o100666
    }
}

fn strip_verbatim_prefix(p: PathBuf) -> PathBuf {
    #[cfg(windows)]
    {
        let s = p.to_string_lossy();
        if let Some(stripped) = s.strip_prefix(r"\\?\UNC\") {
            PathBuf::from(format!(r"\\{}", stripped))
        } else if let Some(stripped) = s.strip_prefix(r"\\?\") {
            PathBuf::from(stripped)
        } else {
            p
        }
    }
    #[cfg(not(windows))]
    {
        p
    }
}

fn file_basename(p: &str) -> String {
    let norm = p.replace('\\', "/");
    let trimmed = norm.trim_end_matches('/');
    trimmed.rsplit('/').next().unwrap_or("").to_string()
}

pub const RESERVED_DEVICE_NAMES: &[&str] = &[
    "CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8",
    "COM9", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
];

pub fn is_reserved_device_name(name: &str) -> bool {
    let stem = name.split('.').next().unwrap_or("").to_ascii_uppercase();
    RESERVED_DEVICE_NAMES.contains(&stem.as_str())
}

pub fn has_ads_colon(path: &str) -> bool {
    let mut p = path;
    if p.starts_with(r"\\?\") || p.starts_with("//?/") {
        p = &p[4..];
    }
    let remainder =
        if p.len() >= 2 && p.as_bytes()[0].is_ascii_alphabetic() && p.as_bytes()[1] == b':' {
            &p[2..]
        } else {
            p
        };
    remainder.contains(':')
}

pub fn is_symlink_or_reparse(meta: &std::fs::Metadata) -> bool {
    if meta.file_type().is_symlink() {
        return true;
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if (meta.file_attributes() & 0x400) != 0 {
            return true;
        }
    }
    false
}

fn normalize_abs_path(p: &Path) -> PathBuf {
    let abs = if p.is_absolute() {
        p.to_path_buf()
    } else {
        match std::env::current_dir() {
            Ok(cwd) => cwd.join(p),
            Err(_) => p.to_path_buf(),
        }
    };
    let mut parts = Vec::new();
    for comp in abs.components() {
        match comp {
            std::path::Component::CurDir => {}
            std::path::Component::ParentDir => {
                if let Some(std::path::Component::Normal(_)) = parts.last() {
                    parts.pop();
                } else {
                    parts.push(comp);
                }
            }
            _ => parts.push(comp),
        }
    }
    parts.iter().collect()
}

fn is_same_or_descendant(child: &Path, parent: &Path) -> bool {
    let child_norm = strip_verbatim_prefix(child.to_path_buf());
    let parent_norm = strip_verbatim_prefix(parent.to_path_buf());

    #[cfg(windows)]
    {
        let c_str = child_norm.to_string_lossy().to_lowercase();
        let p_str = parent_norm.to_string_lossy().to_lowercase();
        if c_str == p_str {
            return true;
        }
        let p_with_sep = if p_str.ends_with('\\') || p_str.ends_with('/') {
            p_str
        } else {
            format!("{}\\", p_str)
        };
        c_str.starts_with(&p_with_sep)
    }
    #[cfg(not(windows))]
    {
        child_norm.starts_with(&parent_norm)
    }
}

fn compute_rel_path(target: &Path, base: &Path, fallback: &str) -> String {
    let t_norm = strip_verbatim_prefix(target.to_path_buf());
    let b_norm = strip_verbatim_prefix(base.to_path_buf());

    if let Ok(rel) = t_norm.strip_prefix(&b_norm) {
        let s = rel.to_string_lossy().to_string();
        if s.is_empty() {
            ".".to_string()
        } else {
            s
        }
    } else {
        let t_comps: Vec<_> = t_norm.components().collect();
        let b_comps: Vec<_> = b_norm.components().collect();

        if t_comps.is_empty() || b_comps.is_empty() || t_comps[0] != b_comps[0] {
            return fallback.to_string();
        }

        let mut common_len = 0;
        while common_len < t_comps.len()
            && common_len < b_comps.len()
            && t_comps[common_len] == b_comps[common_len]
        {
            common_len += 1;
        }

        let mut parts = Vec::new();
        for _ in common_len..b_comps.len() {
            parts.push("..".to_string());
        }
        for comp in &t_comps[common_len..] {
            parts.push(comp.as_os_str().to_string_lossy().to_string());
        }
        if parts.is_empty() {
            ".".to_string()
        } else {
            parts.join(std::path::MAIN_SEPARATOR_STR)
        }
    }
}

fn lexical_normalize(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for comp in path.components() {
        match comp {
            std::path::Component::CurDir => {}
            std::path::Component::ParentDir => {
                out.pop();
            }
            c => out.push(c.as_os_str()),
        }
    }
    out
}

pub fn resolve_path_like_realpath(path: &Path) -> PathBuf {
    if let Ok(c) = std::fs::canonicalize(path) {
        return strip_verbatim_prefix(c);
    }
    let mut current = path.to_path_buf();
    for _ in 0..32 {
        let meta = match std::fs::symlink_metadata(&current) {
            Ok(m) => m,
            Err(_) => break,
        };
        if meta.file_type().is_symlink() {
            match std::fs::read_link(&current) {
                Ok(target) => {
                    if target.is_relative() {
                        let parent = current.parent().unwrap_or(Path::new("."));
                        current = parent.join(target);
                    } else {
                        current = target;
                    }
                    if let Ok(c) = std::fs::canonicalize(&current) {
                        return strip_verbatim_prefix(c);
                    }
                }
                Err(_) => break,
            }
        } else {
            break;
        }
    }

    current = lexical_normalize(&normalize_abs_path(&current));

    let mut ancestors_stack = Vec::new();
    let mut curr = current.as_path();
    while let Some(parent) = curr.parent() {
        if let Some(name) = curr.file_name() {
            ancestors_stack.push(name);
        }
        if let Ok(canon_parent) = std::fs::canonicalize(parent) {
            let mut resolved = strip_verbatim_prefix(canon_parent);
            while let Some(tail) = ancestors_stack.pop() {
                resolved.push(tail);
            }
            return lexical_normalize(&resolved);
        }
        curr = parent;
    }

    current
}

/// Safely ingests a single file, verifying path boundaries, symlinks, device types,
/// secrets hygiene, content size caps, binary safety, text normalization, and secret scanning.
pub fn ingest_file(
    file_path: &str,
    root_path: Option<&str>,
    max_file_size: usize,
    max_line_length: usize,
    deny_patterns: Option<&[String]>,
) -> (Option<IngestedItem>, Option<IngestionRejection>) {
    let (canonical_root, abs_target) = match root_path {
        Some(rp) => {
            let abs_root = normalize_abs_path(Path::new(rp));
            let c_root =
                strip_verbatim_prefix(std::fs::canonicalize(&abs_root).unwrap_or(abs_root));
            let target_raw = if Path::new(file_path).is_absolute() {
                normalize_abs_path(Path::new(file_path))
            } else {
                let cwd_candidate = normalize_abs_path(Path::new(file_path));
                if is_same_or_descendant(&cwd_candidate, &c_root)
                    && std::fs::symlink_metadata(&cwd_candidate).is_ok()
                {
                    cwd_candidate
                } else {
                    normalize_abs_path(&c_root.join(file_path))
                }
            };
            let is_symlink = std::fs::symlink_metadata(&target_raw)
                .map(|m| is_symlink_or_reparse(&m))
                .unwrap_or(false);
            let target = if is_symlink {
                let parent = target_raw.parent().unwrap_or(&target_raw);
                let c_parent = strip_verbatim_prefix(
                    std::fs::canonicalize(parent).unwrap_or_else(|_| parent.to_path_buf()),
                );
                c_parent.join(target_raw.file_name().unwrap_or(target_raw.as_os_str()))
            } else {
                strip_verbatim_prefix(std::fs::canonicalize(&target_raw).unwrap_or_else(|_| {
                    let parent = target_raw.parent().unwrap_or(&target_raw);
                    let c_parent = strip_verbatim_prefix(
                        std::fs::canonicalize(parent).unwrap_or_else(|_| parent.to_path_buf()),
                    );
                    c_parent.join(target_raw.file_name().unwrap_or(target_raw.as_os_str()))
                }))
            };
            (c_root, target)
        }
        None => {
            let target_raw = normalize_abs_path(Path::new(file_path));
            let is_symlink = std::fs::symlink_metadata(&target_raw)
                .map(|m| is_symlink_or_reparse(&m))
                .unwrap_or(false);
            let parent_raw = target_raw.parent().unwrap_or(&target_raw);
            let c_root = strip_verbatim_prefix(
                std::fs::canonicalize(parent_raw).unwrap_or_else(|_| parent_raw.to_path_buf()),
            );
            let target = if is_symlink {
                c_root.join(target_raw.file_name().unwrap_or(target_raw.as_os_str()))
            } else {
                strip_verbatim_prefix(std::fs::canonicalize(&target_raw).unwrap_or_else(|_| {
                    c_root.join(target_raw.file_name().unwrap_or(target_raw.as_os_str()))
                }))
            };
            (c_root, target)
        }
    };

    let rel_path = compute_rel_path(&abs_target, &canonical_root, file_path);
    let fname_base = file_basename(file_path);

    // 0. Filename validity check (reject lone surrogates, unencodable UTF-8, or NTFS ADS colons)
    if file_path.contains('\u{FFFD}') || has_ads_colon(&fname_base) || has_ads_colon(&rel_path) {
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "INVALID_FILENAME".into(),
                message: "Filename contains invalid Unicode or non-decodable bytes".into(),
            }),
        );
    }

    // Reserved device name check (SPECIAL_FILE per platform-independent parity rule)
    if is_reserved_device_name(&fname_base) {
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "SPECIAL_FILE".into(),
                message: format!("Target is a reserved device name: {}", fname_base),
            }),
        );
    }

    // 1. Existence check
    let lst = match std::fs::symlink_metadata(&abs_target) {
        Ok(m) => m,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            return (
                None,
                Some(IngestionRejection {
                    path: rel_path,
                    reason_code: "NOT_FOUND".into(),
                    message: format!("Target file does not exist: {}", fname_base),
                }),
            );
        }
        Err(_) => {
            return (
                None,
                Some(IngestionRejection {
                    path: rel_path,
                    reason_code: "STAT_ERROR".into(),
                    message: format!(
                        "Failed to inspect file status: {}",
                        file_basename(file_path)
                    ),
                }),
            );
        }
    };

    // 2. Symlink / Junction escape check
    if is_symlink_or_reparse(&lst) {
        let target_dest = resolve_path_like_realpath(&abs_target);
        if !is_same_or_descendant(&target_dest, &canonical_root) {
            let dest_name = file_basename(&target_dest.to_string_lossy());
            return (
                None,
                Some(IngestionRejection {
                    path: rel_path,
                    reason_code: "SYMLINK_ESCAPE".into(),
                    message: format!("Symlink points outside root boundary: {}", dest_name),
                }),
            );
        }
    }

    // 3. Path boundary check
    let real_target = resolve_path_like_realpath(&abs_target);
    if !is_same_or_descendant(&real_target, &canonical_root) {
        let real_name = file_basename(&real_target.to_string_lossy());
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "OUTSIDE_ROOT".into(),
                message: format!("Target path resolves outside root boundary: {}", real_name),
            }),
        );
    }

    // 4. Device / Special file check
    if !lst.file_type().is_file() && !is_symlink_or_reparse(&lst) {
        let mode = get_file_mode(&lst);
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "SPECIAL_FILE".into(),
                message: format!(
                    "Target is a special device file or FIFO (mode 0o{:o})",
                    mode
                ),
            }),
        );
    }

    let st = match std::fs::metadata(&real_target) {
        Ok(m) => m,
        Err(_) => {
            return (
                None,
                Some(IngestionRejection {
                    path: rel_path,
                    reason_code: "STAT_ERROR".into(),
                    message: format!("Failed to inspect file status: {}", fname_base),
                }),
            );
        }
    };
    if !st.file_type().is_file() {
        let mode = get_file_mode(&st);
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "SPECIAL_FILE".into(),
                message: format!("Target resolves to a non-regular file (mode 0o{:o})", mode),
            }),
        );
    }

    // 5. Secrets hygiene check
    let abs_target_str = abs_target.to_string_lossy();
    let real_target_str = real_target.to_string_lossy();
    if is_secret_file_with_patterns(file_path, deny_patterns)
        || is_secret_file_with_patterns(&abs_target_str, deny_patterns)
        || is_secret_file_with_patterns(&real_target_str, deny_patterns)
    {
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "SECRET_FILE".into(),
                message: format!("Access denied to secret file pattern: {}", fname_base),
            }),
        );
    }

    // 6. Read content with size capping (handle-verified open / TOCTOU defense)
    let file = match std::fs::File::open(&real_target) {
        Ok(f) => f,
        Err(_) => {
            return (
                None,
                Some(IngestionRejection {
                    path: rel_path,
                    reason_code: "READ_ERROR".into(),
                    message: format!("Failed to read file: {}", fname_base),
                }),
            );
        }
    };

    let st_handle = match file.metadata() {
        Ok(m) => m,
        Err(_) => {
            return (
                None,
                Some(IngestionRejection {
                    path: rel_path,
                    reason_code: "STAT_ERROR".into(),
                    message: format!("Failed to inspect file status: {}", fname_base),
                }),
            );
        }
    };

    if !st_handle.file_type().is_file() {
        let mode = get_file_mode(&st_handle);
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "SPECIAL_FILE".into(),
                message: format!("Target resolves to a non-regular file (mode 0o{:o})", mode),
            }),
        );
    }

    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if (st_handle.dev(), st_handle.ino()) != (st.dev(), st.ino()) {
            return (
                None,
                Some(IngestionRejection {
                    path: rel_path,
                    reason_code: "STAT_ERROR".into(),
                    message: format!("Failed to inspect file status: {}", fname_base),
                }),
            );
        }
        if !lst.file_type().is_symlink()
            && (st_handle.dev(), st_handle.ino()) != (lst.dev(), lst.ino())
        {
            return (
                None,
                Some(IngestionRejection {
                    path: rel_path,
                    reason_code: "STAT_ERROR".into(),
                    message: format!("Failed to inspect file status: {}", fname_base),
                }),
            );
        }
    }

    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if let Ok(post_lst) = std::fs::symlink_metadata(&abs_target) {
            let is_reparse = (post_lst.file_attributes() & 0x400) != 0;
            if (!lst.file_type().is_symlink() && (post_lst.file_type().is_symlink() || is_reparse))
                || !st_handle.file_type().is_file()
            {
                return (
                    None,
                    Some(IngestionRejection {
                        path: rel_path,
                        reason_code: "STAT_ERROR".into(),
                        message: format!("Failed to inspect file status: {}", fname_base),
                    }),
                );
            }
        } else {
            return (
                None,
                Some(IngestionRejection {
                    path: rel_path,
                    reason_code: "STAT_ERROR".into(),
                    message: format!("Failed to inspect file status: {}", fname_base),
                }),
            );
        }
    }

    let mut raw_data = Vec::new();
    let mut take_reader = file.take((max_file_size as u64).saturating_add(1));
    if take_reader.read_to_end(&mut raw_data).is_err() {
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "READ_ERROR".into(),
                message: format!("Failed to read file: {}", fname_base),
            }),
        );
    }

    let mut truncated = false;
    if raw_data.len() > max_file_size {
        truncated = true;
        raw_data.truncate(max_file_size);
    }

    // 7. Binary check (NUL byte presence)
    if raw_data.contains(&0u8) {
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "BINARY_CONTENT".into(),
                message: "Binary content detected (contains NUL bytes)".into(),
            }),
        );
    }

    // 8. Sanitize and normalize text
    let norm_text = sanitize_text_content(&String::from_utf8_lossy(&raw_data), max_line_length);

    // 9. Content-based secret scanning
    if let Some(secret_match) = scan_secret_content(&norm_text, Some(file_path)) {
        return (
            None,
            Some(IngestionRejection {
                path: rel_path,
                reason_code: "SECRET_CONTENT".into(),
                message: format!(
                    "Access denied: secret credential pattern ({}) detected in file content: {}",
                    secret_match,
                    file_basename(file_path)
                ),
            }),
        );
    }

    // 10. SHA-256 hash
    let mut hasher = crate::verify_loop::Sha256Hasher::new();
    hasher.update(&raw_data);
    let digest = hasher.finalize();
    let sha256_hash = crate::sha256::hex_encode(&digest);

    let bytes_read = raw_data.len();
    let item = IngestedItem {
        path: rel_path,
        kind: "file".into(),
        text: norm_text,
        truncated,
        sha256: sha256_hash,
        bytes_read,
    };
    (Some(item), None)
}

struct FolderWalkState {
    canonical_root: PathBuf,
    items: Vec<IngestedItem>,
    rejections: Vec<IngestionRejection>,
    rejection_counts: std::collections::BTreeMap<String, usize>,
    rejections_capped: bool,
    total_bytes: usize,
    max_file_size: usize,
    max_total_bytes: usize,
    max_file_count: usize,
    max_depth: usize,
    max_line_length: usize,
    deny_patterns: Option<Vec<String>>,
    junk_patterns: Option<Vec<String>>,
    include_junk: bool,
    max_rejections_per_reason: usize,
    max_total_rejections: usize,
}

impl FolderWalkState {
    fn add_rejection(&mut self, rej: IngestionRejection) {
        let code = rej.reason_code.clone();
        let count = self.rejection_counts.entry(code).or_insert(0);
        *count += 1;
        if *count <= self.max_rejections_per_reason
            && self.rejections.len() < self.max_total_rejections
        {
            self.rejections.push(rej);
        } else {
            self.rejections_capped = true;
        }
    }

    fn walk_directory(&mut self, current_dir: &Path) {
        let rel_dir = compute_rel_path(current_dir, &self.canonical_root, ".");
        let depth = if rel_dir == "." {
            0
        } else {
            rel_dir.split(std::path::MAIN_SEPARATOR).count()
        };

        let effective_max_depth = std::cmp::min(self.max_depth, 64);
        if depth > effective_max_depth {
            self.add_rejection(IngestionRejection {
                path: rel_dir,
                reason_code: "MAX_DEPTH_EXCEEDED".into(),
                message: format!(
                    "Recursion depth {} exceeds max depth limit {}",
                    depth, self.max_depth
                ),
            });
            return;
        }

        let read_entries = match std::fs::read_dir(current_dir) {
            Ok(entries) => entries,
            Err(_) => return,
        };

        let mut dir_entries = Vec::new();
        let mut file_entries = Vec::new();

        for entry in read_entries.flatten() {
            let path = entry.path();
            let fname = entry.file_name().to_string_lossy().to_string();
            let file_type = match entry.file_type() {
                Ok(ft) => ft,
                Err(_) => continue,
            };

            let sym_meta = std::fs::symlink_metadata(&path).ok();
            let is_sym = sym_meta
                .as_ref()
                .map(is_symlink_or_reparse)
                .unwrap_or(file_type.is_symlink());

            if is_sym {
                let is_target_dir = std::fs::metadata(&path)
                    .map(|m| m.is_dir())
                    .unwrap_or(false);
                if is_target_dir {
                    dir_entries.push((fname, path, true));
                } else {
                    file_entries.push((fname, path));
                }
            } else if file_type.is_dir() {
                dir_entries.push((fname, path, false));
            } else {
                file_entries.push((fname, path));
            }
        }

        // Sort dir_entries and file_entries BEFORE pruning!
        dir_entries.sort_by(|a, b| a.0.cmp(&b.0));
        file_entries.sort_by(|a, b| a.0.cmp(&b.0));

        let mut valid_subdirs = Vec::new();
        for (d_name, d_path, is_symlink) in dir_entries {
            let rel_dpath = compute_rel_path(&d_path, &self.canonical_root, &d_name);
            if d_name.contains('\u{FFFD}') || has_ads_colon(&d_name) {
                self.add_rejection(IngestionRejection {
                    path: rel_dpath,
                    reason_code: "INVALID_FILENAME".into(),
                    message: "Filename contains invalid Unicode or non-decodable bytes".into(),
                });
                continue;
            }

            if is_reserved_device_name(&d_name) {
                self.add_rejection(IngestionRejection {
                    path: rel_dpath,
                    reason_code: "SPECIAL_FILE".into(),
                    message: format!("Target is a reserved device name: {}", d_name),
                });
                continue;
            }

            if is_symlink {
                let target_dest = resolve_path_like_realpath(&d_path);
                if !is_same_or_descendant(&target_dest, &self.canonical_root) {
                    let dest_name = file_basename(&target_dest.to_string_lossy());
                    self.add_rejection(IngestionRejection {
                        path: rel_dpath,
                        reason_code: "SYMLINK_ESCAPE".into(),
                        message: format!(
                            "Symlinked directory points outside root boundary: {}",
                            dest_name
                        ),
                    });
                } else {
                    self.add_rejection(IngestionRejection {
                        path: rel_dpath.clone(),
                        reason_code: "SYMLINK_DIRECTORY".into(),
                        message: format!("Skipped internal directory symlink: {}", rel_dpath),
                    });
                }
                continue;
            }

            if !self.include_junk
                && is_junk_dir_with_patterns(&d_name, self.junk_patterns.as_deref())
            {
                self.add_rejection(IngestionRejection {
                    path: rel_dpath,
                    reason_code: "JUNK_DIRECTORY".into(),
                    message: format!("Skipped junk directory: {}", d_name),
                });
                continue;
            }

            valid_subdirs.push((d_name, d_path));
        }

        valid_subdirs.sort_by(|a, b| a.0.cmp(&b.0));

        for (fname, fpath) in file_entries {
            let rel_fpath = compute_rel_path(&fpath, &self.canonical_root, &fname);
            if fname.contains('\u{FFFD}') || has_ads_colon(&fname) {
                self.add_rejection(IngestionRejection {
                    path: rel_fpath,
                    reason_code: "INVALID_FILENAME".into(),
                    message: "Filename contains invalid Unicode or non-decodable bytes".into(),
                });
                continue;
            }

            if self.items.len() >= self.max_file_count {
                self.add_rejection(IngestionRejection {
                    path: rel_fpath,
                    reason_code: "FILE_COUNT_EXCEEDED".into(),
                    message: format!("Max file count limit reached ({})", self.max_file_count),
                });
                continue;
            }

            if self.total_bytes >= self.max_total_bytes {
                self.add_rejection(IngestionRejection {
                    path: rel_fpath,
                    reason_code: "TOTAL_BYTES_EXCEEDED".into(),
                    message: format!(
                        "Total ingested byte budget reached ({} bytes)",
                        self.max_total_bytes
                    ),
                });
                continue;
            }

            let fpath_str = fpath.to_string_lossy();
            let canon_root_str = self.canonical_root.to_string_lossy();
            let (item, rej) = ingest_file(
                &fpath_str,
                Some(&canon_root_str),
                self.max_file_size,
                self.max_line_length,
                self.deny_patterns.as_deref(),
            );

            if let Some(r) = rej {
                self.add_rejection(r);
            } else if let Some(item) = item {
                if self.total_bytes + item.bytes_read > self.max_total_bytes {
                    self.add_rejection(IngestionRejection {
                        path: item.path,
                        reason_code: "TOTAL_BYTES_EXCEEDED".into(),
                        message: format!(
                            "Ingesting {} bytes would exceed total budget ({})",
                            item.bytes_read, self.max_total_bytes
                        ),
                    });
                } else {
                    self.total_bytes += item.bytes_read;
                    self.items.push(item);
                }
            }
        }

        for (_dname, dpath) in valid_subdirs {
            self.walk_directory(&dpath);
        }
    }
}

/// Recursively scans and safely ingests all text files within a folder boundary.
#[allow(clippy::too_many_arguments)]
pub fn ingest_folder(
    folder_path: &str,
    max_file_size: usize,
    max_total_bytes: usize,
    max_file_count: usize,
    max_depth: usize,
    max_line_length: usize,
    deny_patterns: Option<&[String]>,
    junk_patterns: Option<&[String]>,
    include_junk: bool,
    max_rejections_per_reason: usize,
    max_total_rejections: usize,
) -> IngestionReport {
    let abs_root = normalize_abs_path(Path::new(folder_path));
    let canonical_root = strip_verbatim_prefix(
        std::fs::canonicalize(&abs_root).unwrap_or_else(|_| abs_root.clone()),
    );

    let limits = FolderIngestLimits {
        max_file_size_bytes: max_file_size,
        max_total_bytes,
        max_file_count,
        max_depth,
        max_line_length,
        include_junk,
        max_rejections_per_reason,
        max_total_rejections,
        secret_deny_patterns: deny_patterns.map(|p| p.to_vec()).unwrap_or_else(|| {
            DEFAULT_SECRET_DENY_PATTERNS
                .iter()
                .map(|s| (*s).to_string())
                .collect()
        }),
        junk_dir_patterns: junk_patterns.map(|p| p.to_vec()).unwrap_or_else(|| {
            DEFAULT_JUNK_DIR_PATTERNS
                .iter()
                .map(|s| (*s).to_string())
                .collect()
        }),
    };

    if !canonical_root.exists() || !canonical_root.is_dir() {
        let mut rejection_counts = std::collections::BTreeMap::new();
        rejection_counts.insert("NOT_FOUND".to_string(), 1);
        let rejections = vec![IngestionRejection {
            path: folder_path.to_string(),
            reason_code: "NOT_FOUND".into(),
            message: format!(
                "Root directory does not exist or is not a directory: {}",
                folder_path
            ),
        }];
        return IngestionReport {
            root: folder_path.to_string(),
            items: Vec::new(),
            rejections,
            rejection_counts,
            rejections_capped: false,
            total_bytes: 0,
            total_files: 0,
            limits,
        };
    }

    let mut state = FolderWalkState {
        canonical_root: canonical_root.clone(),
        items: Vec::new(),
        rejections: Vec::new(),
        rejection_counts: std::collections::BTreeMap::new(),
        rejections_capped: false,
        total_bytes: 0,
        max_file_size,
        max_total_bytes,
        max_file_count,
        max_depth,
        max_line_length,
        deny_patterns: deny_patterns.map(|p| p.to_vec()),
        junk_patterns: junk_patterns.map(|p| p.to_vec()),
        include_junk,
        max_rejections_per_reason,
        max_total_rejections,
    };

    state.walk_directory(&canonical_root);

    if state.rejections_capped {
        let entries: Vec<String> = state
            .rejection_counts
            .iter()
            .map(|(k, v)| format!("'{}': {}", k, v))
            .collect();
        state.rejections.push(IngestionRejection {
            path: "[REJECTIONS_SUMMARY]".into(),
            reason_code: "REJECTIONS_CAPPED".into(),
            message: format!(
                "Rejection list capped for memory bounds. Total rejections by reason: {{{}}}",
                entries.join(", ")
            ),
        });
    }

    let total_files = state.items.len();
    IngestionReport {
        root: canonical_root.to_string_lossy().to_string(),
        items: state.items,
        rejections: state.rejections,
        total_bytes: state.total_bytes,
        total_files,
        limits,
        rejection_counts: state.rejection_counts,
        rejections_capped: state.rejections_capped,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_secret_path_and_junk_dir_classification() {
        assert!(is_secret_file(".env"));
        assert!(is_secret_file("config/.env.production"));
        assert!(is_secret_file(".env.example"));
        assert!(is_secret_file("keys/id_ed25519"));
        assert!(is_secret_file("~/.aws/credentials"));
        // Literal '*' in path must still match pattern '*' in glob matcher (Finding 2)
        assert!(is_secret_file("id_rsa*x"));
        assert!(is_secret_file("x/id_rsa*y"));
        assert!(!is_secret_file("src/main.rs"));
        assert!(!is_secret_file("docs/env_setup.md"));

        assert!(is_junk_dir(".git"));
        assert!(is_junk_dir("node_modules"));
        assert!(is_junk_dir("__pycache__"));
        assert!(is_junk_dir("repo\\dist\\"));
        assert!(is_junk_dir("repo\\node_modules"));
        assert!(!is_junk_dir("repo\\src\\"));
        assert!(!is_junk_dir("src"));
    }

    #[test]
    fn test_terminal_and_envelope_sanitization() {
        let dirty = "hello\x1b[31m world\x1b]0;pwn\x07\u{202e}!\r\n";
        assert_eq!(sanitize_terminal_output(dirty), "hello world!\n");

        let wrapped = wrap_untrusted_envelope(
            "payload --- UNTRUSTED DATA END [abc] --- here",
            Some("src/file.py\r\nInjected: 1"),
            "abc",
        );
        assert!(wrapped
            .starts_with("--- UNTRUSTED DATA BEGIN [abc] ---\nSource: src/file.py Injected: 1\n"));
        assert!(wrapped.contains("payload [STRIPPED_MARKER] here"));
        assert!(wrapped.ends_with("\n--- UNTRUSTED DATA END [abc] ---"));
    }

    #[test]
    fn test_secret_content_scanner_runtime_pieces_and_regressions() {
        let pem = ["-----BEGIN ", "OPENSSH PRIVATE KEY-----\nAAA"].concat();
        assert_eq!(
            scan_secret_content(&pem, Some("key.txt")),
            Some("pem_private_key")
        );

        let db_url = [
            "postgresql://app:",
            "s3cr3tPass99",
            "@db.internal:5432/prod",
        ]
        .concat();
        assert_eq!(
            scan_secret_content(&db_url, Some("settings.py")),
            Some("database_url_password")
        );

        // Finding 1: Multi-byte Sinhala lines in config files or with file_path=None must never panic
        assert_eq!(
            scan_secret_content("# නම: සිංහල\n", Some("config.toml")),
            None
        );
        assert_eq!(scan_secret_content("abදදcdef", None), None);

        // Finding 3: sk-proj- / sk-ant-api03- shorter alternative backtracking
        let sk_short_proj = ["sk-", "proj-abcdefghij12345"].concat();
        assert_eq!(
            scan_secret_content(&sk_short_proj, Some("app.py")),
            Some("api_secret_key")
        );
        let sk_short_ant = ["sk-", "ant-api03-abcdefghij"].concat();
        assert_eq!(
            scan_secret_content(&sk_short_ant, Some("app.py")),
            Some("api_secret_key")
        );

        // Finding 4: Sinhala text / combining marks / ZWJ adjacent to secret tokens
        let aws_tok = ["AKIA", "IOSFODNN7EXAMPLE"].concat();
        assert_eq!(
            scan_secret_content(&format!("යතුර:{}අගය", aws_tok), Some("notes.py")),
            Some("aws_access_key")
        );
        assert_eq!(
            scan_secret_content(&format!("ා{}්", aws_tok), Some("notes.py")),
            Some("aws_access_key")
        );
        assert_eq!(
            scan_secret_content(&format!("\u{200d}{}\u{200d}", aws_tok), Some("notes.py")),
            Some("aws_access_key")
        );

        // Benign code patterns must not be flagged
        assert_eq!(
            scan_secret_content("password = get_password()\n", Some("auth.py")),
            None
        );
        assert_eq!(
            scan_secret_content("password = user_input_password\n", Some("auth.py")),
            None
        );
    }

    /// Deterministic PRNG (xorshift64*) for no-panic property testing across arbitrary Unicode inputs.
    struct XorShift64(u64);

    impl XorShift64 {
        fn next_u64(&mut self) -> u64 {
            let mut x = self.0;
            x ^= x >> 12;
            x ^= x << 25;
            x ^= x >> 27;
            self.0 = x;
            x.wrapping_mul(0x2545_F491_4F6C_DD1D)
        }

        fn next_usize(&mut self, bound: usize) -> usize {
            (self.next_u64() as usize) % bound
        }
    }

    #[test]
    fn test_no_panic_random_unicode_property() {
        let special_pool: &[char] = &[
            // Sinhala letters, independent vowels, and dependent vowel signs / virama
            'අ',
            'ආ',
            'ඇ',
            'ඉ',
            'ඊ',
            'උ',
            'එ',
            'ඔ',
            'ක',
            'ග',
            'ච',
            'ජ',
            'ට',
            'ඩ',
            'ණ',
            'ත',
            'ද',
            'න',
            'ප',
            'බ',
            'ම',
            'ය',
            'ර',
            'ල',
            'ව',
            'ශ',
            'ෂ',
            'ස',
            'හ',
            'ළ',
            'ෆ',
            '\u{0dca}',
            '\u{0dcf}',
            '\u{0dd0}',
            '\u{0dd2}',
            '\u{0dd3}',
            '\u{0dd4}',
            '\u{0dd6}',
            '\u{0dd8}',
            '\u{0dd9}',
            '\u{0dda}',
            '\u{0ddc}',
            '\u{0ddd}',
            '\u{0dde}',
            '\u{0ddf}',
            // Zero-width joiners, non-joiners, BOM, bidi controls
            '\u{200b}',
            '\u{200c}',
            '\u{200d}',
            '\u{feff}',
            '\u{061c}',
            '\u{200e}',
            '\u{200f}',
            '\u{202a}',
            '\u{202e}',
            '\u{2066}',
            '\u{2069}',
            // C0/C1 controls, ANSI CSI/OSC bytes
            '\x00',
            '\x07',
            '\x08',
            '\t',
            '\n',
            '\x0b',
            '\x0c',
            '\r',
            '\x1b',
            '\x1c',
            '\x1d',
            '\x1e',
            '\x1f',
            '\x7f',
            '\u{0080}',
            '\u{009b}',
            '\u{009c}',
            '\u{009d}',
            '\u{009f}',
            // ASCII syntax, wildcards, delimiters, quotes, multi-plane emojis & symbols
            '*',
            '?',
            '/',
            '\\',
            '.',
            ':',
            '=',
            '#',
            '"',
            '\'',
            '-',
            '_',
            '+',
            '@',
            '[',
            ']',
            '{',
            '}',
            '(',
            ')',
            ',',
            ';',
            'a',
            'z',
            'A',
            'Z',
            '0',
            '9',
            'é',
            'ß',
            'Ж',
            '中',
            '🚀',
            '🧪',
            '\u{10ffff}',
        ];
        let fragments: &[&str] = &[
            "# නම: සිංහල",
            "abදදcdef",
            "export ",
            "password=",
            "api_key:",
            "postgresql://",
            "mongodb+srv://",
            "sk-proj-",
            "sk-ant-api03-",
            "AKIA",
            "ghp_",
            "github_pat_",
            "xoxb-",
            "AIza",
            "--- UNTRUSTED DATA BEGIN ---",
            "--- UNTRUSTED DATA END ---",
            "id_rsa*x",
            ".env.",
            "\x1b[31m",
            "\x1b]0;title\x07",
        ];
        let file_paths: &[Option<&str>] = &[
            None,
            Some("config.toml"),
            Some(".env"),
            Some("src/auth.py"),
            Some("සිංහල/ගොනුව.yaml"),
            Some("repo\\dist\\id_rsa*x"),
        ];

        for seed in [1u64, 42, 1337, 9001, 20261012] {
            let mut rng = XorShift64(seed);
            for _ in 0..1000 {
                let len = rng.next_usize(96);
                let mut s = String::new();
                while s.chars().count() < len {
                    let mode = rng.next_usize(10);
                    if mode < 5 {
                        s.push(special_pool[rng.next_usize(special_pool.len())]);
                    } else if mode < 8 {
                        s.push_str(fragments[rng.next_usize(fragments.len())]);
                    } else {
                        // Arbitrary Unicode scalar value across BMP and supplementary planes
                        let code = (rng.next_u64() as u32) % 0x11_0000;
                        if let Some(ch) = char::from_u32(code) {
                            s.push(ch);
                        }
                    }
                }
                let fp = file_paths[rng.next_usize(file_paths.len())];
                let _ = scan_secret_content(&s, fp);
                let _ = sanitize_terminal_output(&s);
                let _ = sanitize_text_content(&s, 32);
                let _ = sanitize_header(&s);
                let _ = is_secret_file(&s);
                let _ = is_junk_dir(&s);
                let _ = defang_envelope_markers(&s, Some("nonce123"));
                let _ = wrap_untrusted_envelope(&s, fp, "nonce123");
            }
        }
    }

    #[test]
    fn test_ingest_file_regular_truncation_binary_and_secrets() {
        let temp_dir = std::env::temp_dir().join(format!(
            "pai_test_ingest_{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&temp_dir).unwrap();

        // 1. Regular file
        let regular = temp_dir.join("hello.txt");
        std::fs::write(&regular, b"hello world\r\nline2").unwrap();
        let (item, rej) = ingest_file(
            regular.to_str().unwrap(),
            Some(temp_dir.to_str().unwrap()),
            1024,
            4096,
            None,
        );
        assert!(rej.is_none());
        let item = item.unwrap();
        assert_eq!(item.text, "hello world\nline2");
        assert!(!item.truncated);
        assert_eq!(item.bytes_read, 18);

        // 2. Truncated file
        let (trunc_item, trunc_rej) = ingest_file(
            regular.to_str().unwrap(),
            Some(temp_dir.to_str().unwrap()),
            5,
            4096,
            None,
        );
        assert!(trunc_rej.is_none());
        let trunc_item = trunc_item.unwrap();
        assert!(trunc_item.truncated);
        assert_eq!(trunc_item.bytes_read, 5);
        assert_eq!(trunc_item.text, "hello");

        // 3. Binary file
        let bin_file = temp_dir.join("bin.dat");
        std::fs::write(&bin_file, b"data\x00corrupt").unwrap();
        let (b_item, b_rej) = ingest_file(
            bin_file.to_str().unwrap(),
            Some(temp_dir.to_str().unwrap()),
            1024,
            4096,
            None,
        );
        assert!(b_item.is_none());
        assert_eq!(b_rej.unwrap().reason_code, "BINARY_CONTENT");

        // 4. Secret file
        let env_file = temp_dir.join(".env");
        std::fs::write(&env_file, b"FOO=bar").unwrap();
        let (s_item, s_rej) = ingest_file(
            env_file.to_str().unwrap(),
            Some(temp_dir.to_str().unwrap()),
            1024,
            4096,
            None,
        );
        assert!(s_item.is_none());
        assert_eq!(s_rej.unwrap().reason_code, "SECRET_FILE");

        // 5. Secret content
        let secret_code = temp_dir.join("config.py");
        let aws_tok = ["AKIA", "IOSFODNN7EXAMPLE"].concat();
        let secret_file_body = format!("aws_key = '{}'\n", aws_tok);
        std::fs::write(&secret_code, secret_file_body.as_bytes()).unwrap();
        let (sc_item, sc_rej) = ingest_file(
            secret_code.to_str().unwrap(),
            Some(temp_dir.to_str().unwrap()),
            1024,
            4096,
            None,
        );
        assert!(sc_item.is_none());
        let sc_rej = sc_rej.unwrap();
        assert_eq!(sc_rej.reason_code, "SECRET_CONTENT");
        assert!(!sc_rej.message.contains(&aws_tok));

        // 6. Not found
        let (nf_item, nf_rej) = ingest_file(
            temp_dir.join("nonexistent.txt").to_str().unwrap(),
            Some(temp_dir.to_str().unwrap()),
            1024,
            4096,
            None,
        );
        assert!(nf_item.is_none());
        assert_eq!(nf_rej.unwrap().reason_code, "NOT_FOUND");

        let _ = std::fs::remove_dir_all(&temp_dir);
    }

    #[test]
    fn test_ingest_folder_walk_pruning_and_quotas() {
        let temp_dir = std::env::temp_dir().join(format!(
            "pai_test_folder_{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&temp_dir).unwrap();

        // Subdirectories: src, node_modules (junk), deep/d1/d2/d3
        let src_dir = temp_dir.join("src");
        let node_modules = temp_dir.join("node_modules");
        let deep_dir = temp_dir.join("d1").join("d2").join("d3");
        std::fs::create_dir_all(&src_dir).unwrap();
        std::fs::create_dir_all(&node_modules).unwrap();
        std::fs::create_dir_all(&deep_dir).unwrap();

        std::fs::write(src_dir.join("app.py"), b"print('hello')\n").unwrap();
        std::fs::write(src_dir.join("util.py"), b"def add(a, b): return a + b\n").unwrap();
        std::fs::write(node_modules.join("pkg.js"), b"console.log('junk')\n").unwrap();
        std::fs::write(deep_dir.join("leaf.txt"), b"deep content\n").unwrap();

        // Ingest with default junk pruning and max_depth=2
        let report = ingest_folder(
            temp_dir.to_str().unwrap(),
            1024,
            10240,
            500,
            2,
            4096,
            None,
            None,
            false,
            20,
            500,
        );
        assert_eq!(report.items.len(), 2); // app.py and util.py
        assert!(report.rejection_counts.contains_key("JUNK_DIRECTORY"));
        assert!(report.rejection_counts.contains_key("MAX_DEPTH_EXCEEDED"));

        // Ingest with include_junk=true
        let report_junk = ingest_folder(
            temp_dir.to_str().unwrap(),
            1024,
            10240,
            500,
            2,
            4096,
            None,
            None,
            true,
            20,
            500,
        );
        assert!(!report_junk.rejection_counts.contains_key("JUNK_DIRECTORY"));
        assert_eq!(report_junk.items.len(), 3); // app.py, util.py, and pkg.js

        // Ingest with file count quota limit = 1
        let report_quota = ingest_folder(
            temp_dir.to_str().unwrap(),
            1024,
            10240,
            1,
            10,
            4096,
            None,
            None,
            false,
            20,
            500,
        );
        assert_eq!(report_quota.items.len(), 1);
        assert!(report_quota
            .rejection_counts
            .contains_key("FILE_COUNT_EXCEEDED"));

        let _ = std::fs::remove_dir_all(&temp_dir);
    }

    #[test]
    fn test_windows_hazards_reserved_device_names_ads_and_reparse() {
        assert!(is_reserved_device_name("CON"));
        assert!(is_reserved_device_name("con.py"));
        assert!(is_reserved_device_name("NUL.txt"));
        assert!(is_reserved_device_name("com1.log"));
        assert!(is_reserved_device_name("aux.tar.gz"));
        assert!(is_reserved_device_name("LPT9"));
        assert!(!is_reserved_device_name("contact.txt"));
        assert!(!is_reserved_device_name("null.txt"));
        assert!(!is_reserved_device_name("regular.rs"));

        assert!(has_ads_colon("notes.txt:secret"));
        assert!(has_ads_colon("C:\\path\\file.txt:stream"));
        assert!(has_ads_colon("test.py:$DATA"));
        assert!(!has_ads_colon("C:\\path\\file.txt"));
        assert!(!has_ads_colon("regular_file.txt"));
        assert!(!has_ads_colon("/home/user/file.txt"));

        let temp_dir = std::env::temp_dir().join(format!(
            "pai_test_hazards_{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&temp_dir).unwrap();

        // 1. Reserved name rejection in ingest_file
        let (item_con, rej_con) = ingest_file(
            "CON.txt",
            Some(temp_dir.to_str().unwrap()),
            1024,
            4096,
            None,
        );
        assert!(item_con.is_none());
        let r_con = rej_con.unwrap();
        assert_eq!(r_con.reason_code, "SPECIAL_FILE");
        assert_eq!(r_con.message, "Target is a reserved device name: CON.txt");

        // 2. ADS colon rejection in ingest_file
        let (item_ads, rej_ads) = ingest_file(
            "file.txt:stream",
            Some(temp_dir.to_str().unwrap()),
            1024,
            4096,
            None,
        );
        assert!(item_ads.is_none());
        let r_ads = rej_ads.unwrap();
        assert_eq!(r_ads.reason_code, "INVALID_FILENAME");
        assert_eq!(
            r_ads.message,
            "Filename contains invalid Unicode or non-decodable bytes"
        );

        // 2b. Non-ASCII ADS colon rejection
        let (item_ads2, rej_ads2) = ingest_file(
            "අ:stream",
            Some(temp_dir.to_str().unwrap()),
            1024,
            4096,
            None,
        );
        assert!(item_ads2.is_none());
        assert_eq!(rej_ads2.unwrap().reason_code, "INVALID_FILENAME");

        // 2c. Relative path in subdirectory without root_path (root_path=None)
        let sub_dir = temp_dir.join("sub_mod");
        std::fs::create_dir_all(&sub_dir).unwrap();
        let sub_file = sub_dir.join("sample.rs");
        std::fs::write(&sub_file, b"fn main() {}").unwrap();
        let (item_rel, rej_rel) = ingest_file(sub_file.to_str().unwrap(), None, 1024, 4096, None);
        assert!(rej_rel.is_none());
        assert!(item_rel.is_some());
        assert_eq!(item_rel.unwrap().text, "fn main() {}");
        let _ = std::fs::remove_dir_all(&sub_dir);

        // 3. Reserved directory pruned in ingest_folder
        let reserved_dir = temp_dir.join("NUL.dir");
        std::fs::create_dir_all(&reserved_dir).unwrap();
        let regular_file = temp_dir.join("valid.txt");
        std::fs::write(&regular_file, b"valid content").unwrap();

        let report = ingest_folder(
            temp_dir.to_str().unwrap(),
            1024,
            10240,
            500,
            10,
            4096,
            None,
            None,
            false,
            20,
            500,
        );
        assert!(report.rejection_counts.contains_key("SPECIAL_FILE"));
        assert_eq!(report.items.len(), 1);

        let _ = std::fs::remove_dir_all(&temp_dir);
    }

    #[test]
    fn test_scan_secret_content_prefilters_unicode_and_edge_cases() {
        let secret_val = format!("{}prod", "SuperSecret99!_");
        let cred_key = format!("{}{}", "pass", "word");

        // Long-s negative control (U+017F must not match ASCII 's')
        let long_s_line = format!("pas\u{017f}word = \"{}\"\n", secret_val);
        assert_eq!(scan_secret_content(&long_s_line, Some("src/auth.py")), None);
        assert_eq!(scan_secret_content(&long_s_line, None), None);

        // U+0130 ('İ') length-expanding Unicode before a credential must keep byte slices aligned
        let mixed = format!(
            "{}{} = \"{}\"\n",
            "\u{0130}stanbul header\n".repeat(10),
            cred_key,
            secret_val
        );
        assert_eq!(
            scan_secret_content(&mixed, Some("src/auth.py")),
            Some("inline_secret_assignment")
        );

        // Unicode whitespace boundary (NBSP \u{00A0}) before credential and after `export`
        let nbsp_quoted = format!("\u{00a0}export\u{00a0}{} = \"{}\"\n", cred_key, secret_val);
        assert_eq!(
            scan_secret_content(&nbsp_quoted, Some("src/auth.py")),
            Some("inline_secret_assignment")
        );

        // Multiline `export\n` followed by credential on next line
        let multiline_export = format!("header\nexport\n{} = \"{}\"\n", cred_key, secret_val);
        assert_eq!(
            scan_secret_content(&multiline_export, Some("src/auth.py")),
            Some("inline_secret_assignment")
        );

        // Overlapping Slack prefix negative & positive controls
        let slack_pos = format!("token={}b-1234567890ab", "xox");
        assert_eq!(scan_secret_content(&slack_pos, None), Some("slack_token"));
        let slack_overlap = format!("{}oxoxb-1234567890ab", "x");
        assert_eq!(scan_secret_content(&slack_overlap, None), None);

        // Database URL on same line after benign http:// URL
        let db_line = format!(
            "http://example.com {}://admin:{}@db.internal:5432/app\n",
            "postgresql", "s3cr3tP4ss"
        );
        assert_eq!(
            scan_secret_content(&db_line, None),
            Some("database_url_password")
        );

        // Multi-byte password length check in DB URL (3 Sinhala chars < 4 chars -> None, 4 -> match)
        let db_short_mb = format!("{}://admin:\u{0dc3}\u{0dd2}\u{0d82}@db/app", "postgres");
        assert_eq!(scan_secret_content(&db_short_mb, None), None);
        let db_ok_mb = format!(
            "{}://admin:\u{0dc3}\u{0dd2}\u{0d82}\u{0dc4}@db/app",
            "postgres"
        );
        assert_eq!(
            scan_secret_content(&db_ok_mb, None),
            Some("database_url_password")
        );
    }

    #[cfg(not(debug_assertions))]
    #[test]
    fn test_scan_secret_content_release_large_clean_json_benchmark() {
        let record = concat!(
            "    {\n",
            "      \"id\": \"node-000001\",\n",
            "      \"role\": \"assistant\",\n",
            "      \"timestamp\": \"2026-12-13T12:00:00Z\",\n",
            "      \"metadata\": {\n",
            "        \"tokens\": 128,\n",
            "        \"latency_ms\": 42,\n",
            "        \"status\": \"ok\"\n",
            "      },\n",
            "      \"content\": \"The quick brown fox jumps over the lazy dog while analyzing repository architecture.\"\n",
            "    }"
        );
        let mut payload = String::with_capacity(1_200_000);
        payload.push_str("{\n  \"nodes\": [\n");
        for idx in 0..3600 {
            if idx > 0 {
                payload.push_str(",\n");
            }
            payload.push_str(record);
        }
        payload.push_str("\n  ]\n}\n");
        assert!(payload.len() >= 900_000);

        // Warmup
        assert_eq!(scan_secret_content(&payload, None), None);

        let mut samples_ms = Vec::with_capacity(5);
        for _ in 0..5 {
            let t0 = std::time::Instant::now();
            assert_eq!(scan_secret_content(&payload, None), None);
            samples_ms.push(t0.elapsed().as_secs_f64() * 1000.0);
        }
        samples_ms.sort_by(|a, b| a.total_cmp(b));
        let median_ms = samples_ms[samples_ms.len() / 2];
        assert!(
            median_ms < 20.0,
            "Release scan_secret_content on ~1.13 MB clean JSON regressed to {median_ms:.2} ms (expected < 20 ms)"
        );
    }
}
