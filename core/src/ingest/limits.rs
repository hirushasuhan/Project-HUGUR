#![forbid(unsafe_code)]

use serde::{Deserialize, Serialize};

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

/// Structured configuration for [`crate::ingest::ingest_folder`].
#[derive(Debug, Clone)]
pub struct FolderIngestOptions<'a> {
    pub max_file_size: usize,
    pub max_total_bytes: usize,
    pub max_file_count: usize,
    pub max_depth: usize,
    pub max_line_length: usize,
    pub deny_patterns: Option<&'a [String]>,
    pub junk_patterns: Option<&'a [String]>,
    pub include_junk: bool,
    pub max_rejections_per_reason: usize,
    pub max_total_rejections: usize,
}

impl Default for FolderIngestOptions<'_> {
    fn default() -> Self {
        Self {
            max_file_size: DEFAULT_MAX_FILE_SIZE,
            max_total_bytes: DEFAULT_MAX_TOTAL_BYTES,
            max_file_count: DEFAULT_MAX_FILE_COUNT,
            max_depth: DEFAULT_MAX_DEPTH,
            max_line_length: DEFAULT_MAX_LINE_LENGTH,
            deny_patterns: None,
            junk_patterns: None,
            include_junk: false,
            max_rejections_per_reason: DEFAULT_MAX_REJECTIONS_PER_REASON,
            max_total_rejections: DEFAULT_MAX_TOTAL_REJECTIONS,
        }
    }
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
    fn test_get_ingest_limits_and_folder_options_defaults() {
        let limits = get_ingest_limits();
        assert_eq!(limits.max_file_size_bytes, DEFAULT_MAX_FILE_SIZE);
        assert_eq!(limits.max_total_bytes, DEFAULT_MAX_TOTAL_BYTES);
        assert_eq!(limits.max_file_count, DEFAULT_MAX_FILE_COUNT);
        assert_eq!(limits.max_depth, DEFAULT_MAX_DEPTH);
        assert_eq!(limits.max_line_length, DEFAULT_MAX_LINE_LENGTH);

        let opts = FolderIngestOptions::default();
        assert_eq!(opts.max_file_size, DEFAULT_MAX_FILE_SIZE);
        assert_eq!(opts.max_depth, DEFAULT_MAX_DEPTH);
        assert!(!opts.include_junk);
        assert!(opts.deny_patterns.is_none());
        assert!(opts.junk_patterns.is_none());
    }

    #[test]
    fn test_custom_deny_and_junk_patterns() {
        let custom_deny = vec!["*.secret".to_string()];
        assert!(is_secret_file_with_patterns(
            "dir/app.secret",
            Some(&custom_deny)
        ));
        assert!(!is_secret_file_with_patterns(
            "dir/.env",
            Some(&custom_deny)
        ));

        let custom_junk = vec!["scratch*".to_string()];
        assert!(is_junk_dir_with_patterns("scratch_out", Some(&custom_junk)));
        assert!(!is_junk_dir_with_patterns(
            "node_modules",
            Some(&custom_junk)
        ));
    }
}
