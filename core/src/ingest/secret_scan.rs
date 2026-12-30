#![forbid(unsafe_code)]

use super::sanitize::is_python_space;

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

/// Matches ASCII word characters (`[A-Za-z0-9_]`), identical to Python `\w` / `\b` with `re.ASCII`.
fn is_word_char(c: char) -> bool {
    c.is_ascii_alphanumeric() || c == '_'
}

fn has_pem_private_key(text: &str) -> bool {
    const KINDS: &[&str] = &["", "RSA ", "DSA ", "EC ", "OPENSSH ", "PGP ", "ENCRYPTED "];
    for kind in KINDS {
        let marker = format!("-----BEGIN {}PRIVATE KEY-----", kind);
        if text.contains(&marker) {
            return true;
        }
    }
    false
}

fn has_aws_access_key(text: &str) -> bool {
    let chars: Vec<char> = text.chars().collect();
    if chars.len() < 20 {
        return false;
    }
    for i in 0..=chars.len() - 20 {
        if i > 0 && is_word_char(chars[i - 1]) {
            continue;
        }
        let is_akia = chars[i] == 'A'
            && (chars[i + 1] == 'K' || chars[i + 1] == 'S')
            && chars[i + 2] == 'I'
            && chars[i + 3] == 'A';
        if !is_akia {
            continue;
        }
        let tail_ok = chars[i + 4..i + 20]
            .iter()
            .all(|&c| c.is_ascii_digit() || c.is_ascii_uppercase());
        let after_ok = i + 20 == chars.len() || !is_word_char(chars[i + 20]);
        if tail_ok && after_ok {
            return true;
        }
    }
    false
}

fn has_github_token(text: &str) -> bool {
    let chars: Vec<char> = text.chars().collect();
    for i in 0..chars.len() {
        if i > 0 && is_word_char(chars[i - 1]) {
            continue;
        }
        // Check (ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}\b
        if i + 40 <= chars.len()
            && chars[i] == 'g'
            && chars[i + 1] == 'h'
            && matches!(chars[i + 2], 'p' | 'o' | 'u' | 's' | 'r')
            && chars[i + 3] == '_'
        {
            let tail_ok = chars[i + 4..i + 40]
                .iter()
                .all(|&c| c.is_ascii_alphanumeric());
            let after_ok = i + 40 == chars.len() || !is_word_char(chars[i + 40]);
            if tail_ok && after_ok {
                return true;
            }
        }
        // Check github_pat_[A-Za-z0-9_]{22,}\b
        let pat_prefix: &[char] = &['g', 'i', 't', 'h', 'u', 'b', '_', 'p', 'a', 't', '_'];
        if i + pat_prefix.len() + 22 <= chars.len() && &chars[i..i + pat_prefix.len()] == pat_prefix
        {
            let mut j = i + pat_prefix.len();
            while j < chars.len() && (chars[j].is_ascii_alphanumeric() || chars[j] == '_') {
                j += 1;
            }
            let run_len = j - (i + pat_prefix.len());
            let after_ok = j == chars.len() || !is_word_char(chars[j]);
            if run_len >= 22 && after_ok {
                return true;
            }
        }
    }
    false
}

fn has_api_secret_key(text: &str) -> bool {
    let chars: Vec<char> = text.chars().collect();
    let prefixes: &[&[char]] = &[
        &['p', 'r', 'o', 'j', '-'],
        &['a', 'n', 't', '-', 'a', 'p', 'i', '0', '3', '-'],
        &[],
    ];
    for i in 0..chars.len() {
        if i > 0 && is_word_char(chars[i - 1]) {
            continue;
        }
        if i + 3 <= chars.len() && chars[i] == 's' && chars[i + 1] == 'k' && chars[i + 2] == '-' {
            let after_sk = &chars[i + 3..];
            for prefix in prefixes {
                if after_sk.len() < prefix.len() || &after_sk[..prefix.len()] != *prefix {
                    continue;
                }
                let r_chars = &after_sk[prefix.len()..];
                let mut j = 0usize;
                while j < r_chars.len()
                    && (r_chars[j].is_ascii_alphanumeric()
                        || r_chars[j] == '_'
                        || r_chars[j] == '-')
                {
                    j += 1;
                }
                // Backtrack over trailing '-' if needed so the match ends at an ASCII word boundary `\b`
                while j >= 20 {
                    let end_is_word = is_word_char(r_chars[j - 1]);
                    let next_is_word = j < r_chars.len() && is_word_char(r_chars[j]);
                    if end_is_word != next_is_word {
                        return true;
                    }
                    j -= 1;
                }
            }
        }
    }
    false
}

fn has_slack_token(text: &str) -> bool {
    let chars: Vec<char> = text.chars().collect();
    for i in 0..chars.len() {
        if i > 0 && is_word_char(chars[i - 1]) {
            continue;
        }
        if i + 5 <= chars.len()
            && chars[i] == 'x'
            && chars[i + 1] == 'o'
            && chars[i + 2] == 'x'
            && matches!(chars[i + 3], 'b' | 'a' | 'p' | 'r' | 's')
            && chars[i + 4] == '-'
        {
            let mut j = i + 5;
            while j < chars.len() && (chars[j].is_ascii_alphanumeric() || chars[j] == '-') {
                j += 1;
            }
            while j - (i + 5) >= 10 {
                let end_is_word = is_word_char(chars[j - 1]);
                let next_is_word = j < chars.len() && is_word_char(chars[j]);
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
    let chars: Vec<char> = text.chars().collect();
    if chars.len() < 39 {
        return false;
    }
    for i in 0..=chars.len() - 39 {
        if i > 0 && is_word_char(chars[i - 1]) {
            continue;
        }
        if chars[i] == 'A' && chars[i + 1] == 'I' && chars[i + 2] == 'z' && chars[i + 3] == 'a' {
            let tail_ok = chars[i + 4..i + 39]
                .iter()
                .all(|&c| c.is_ascii_alphanumeric() || c == '_' || c == '-');
            if tail_ok {
                let end_is_word = is_word_char(chars[i + 38]);
                let next_is_word = i + 39 < chars.len() && is_word_char(chars[i + 39]);
                if end_is_word != next_is_word {
                    return true;
                }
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
    let k_chars: Vec<char> = key.chars().map(|c| c.to_ascii_lowercase()).collect();
    if k_chars.is_empty()
        || !k_chars
            .iter()
            .all(|&c| c.is_ascii_alphanumeric() || c == '_')
    {
        return false;
    }
    for &core in CRED_CORE_KEYS {
        let core_chars: Vec<char> = core.chars().collect();
        if k_chars.len() < core_chars.len() {
            continue;
        }
        for idx in 0..=k_chars.len() - core_chars.len() {
            if k_chars[idx..idx + core_chars.len()] == core_chars[..] {
                let end_idx = idx + core_chars.len();
                let left_ok = idx == 0 || k_chars[idx - 1] == '_';
                let right_ok = end_idx == k_chars.len()
                    || (k_chars[end_idx] == '_' && end_idx + 1 < k_chars.len());
                if left_ok && right_ok {
                    return true;
                }
            }
        }
    }
    false
}

fn is_valid_db_scheme(scheme: &str) -> bool {
    let s = scheme.to_lowercase();
    if matches!(
        s.as_str(),
        "postgres"
            | "postgresql"
            | "mysql"
            | "mariadb"
            | "mongodb"
            | "mongodb+srv"
            | "redis"
            | "rediss"
            | "amqp"
            | "amqps"
            | "mssql"
    ) {
        return true;
    }
    for prefix in ["postgres+", "postgresql+", "mysql+", "mariadb+", "mssql+"] {
        if let Some(rest) = s.strip_prefix(prefix) {
            if !rest.is_empty()
                && rest
                    .chars()
                    .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_')
            {
                return true;
            }
        }
    }
    false
}

fn has_database_url_password(text: &str) -> bool {
    let chars: Vec<char> = text.chars().collect();
    if chars.len() < 10 {
        return false;
    }
    for sep_idx in 0..=chars.len().saturating_sub(3) {
        if !(chars[sep_idx] == ':' && chars[sep_idx + 1] == '/' && chars[sep_idx + 2] == '/') {
            continue;
        }
        // Walk backwards from `sep_idx` over `[A-Za-z0-9_]` to find candidate scheme starts
        let mut s1 = sep_idx;
        while s1 > 0 && (chars[s1 - 1].is_ascii_alphanumeric() || chars[s1 - 1] == '_') {
            s1 -= 1;
        }
        let mut candidates = Vec::with_capacity(2);
        if s1 > 0 && chars[s1 - 1] == '+' {
            let mut s2 = s1 - 1;
            while s2 > 0 && (chars[s2 - 1].is_ascii_alphanumeric() || chars[s2 - 1] == '_') {
                s2 -= 1;
            }
            if s2 < s1 - 1 {
                candidates.push(s2);
            }
        }
        if s1 < sep_idx {
            candidates.push(s1);
        }

        let scheme_matched = candidates.into_iter().any(|start| {
            let word_boundary_ok = start == 0 || !is_word_char(chars[start - 1]);
            let scheme: String = chars[start..sep_idx].iter().collect();
            word_boundary_ok && is_valid_db_scheme(&scheme)
        });

        if !scheme_matched {
            continue;
        }

        // Parse user: `[^/\s:@\"']*:`
        let mut u = sep_idx + 3;
        while u < chars.len()
            && !matches!(chars[u], '/' | ':' | '@' | '"' | '\'')
            && !is_python_space(chars[u])
        {
            u += 1;
        }
        if u >= chars.len() || chars[u] != ':' {
            continue;
        }

        // Parse pw: `[^/\s@\"']{4,}@`
        let pw_start = u + 1;
        let mut p = pw_start;
        while p < chars.len()
            && !matches!(chars[p], '/' | '@' | '"' | '\'')
            && !is_python_space(chars[p])
        {
            p += 1;
        }
        if p >= chars.len() || chars[p] != '@' || p - pw_start < 4 {
            continue;
        }

        // Parse host: `[^/\s\"']+`
        let host_start = p + 1;
        if host_start < chars.len()
            && !matches!(chars[host_start], '/' | '"' | '\'')
            && !is_python_space(chars[host_start])
        {
            let pw: String = chars[pw_start..p].iter().collect();
            if !is_benign_credential_rhs(&pw, 4) {
                return true;
            }
        }
    }
    false
}

fn has_quoted_inline_credential(text: &str) -> bool {
    let chars: Vec<char> = text.chars().collect();
    let mut i = 0usize;
    while i < chars.len() {
        let boundary_ok =
            i == 0 || matches!(chars[i - 1], ',' | '{') || is_python_space(chars[i - 1]);
        if !boundary_ok {
            i += 1;
            continue;
        }
        let mut j = i;
        // Optional `export\s+`
        if j + 7 <= chars.len() {
            let maybe_export: String = chars[j..j + 6].iter().collect();
            if maybe_export.eq_ignore_ascii_case("export") && is_python_space(chars[j + 6]) {
                j += 6;
                while j < chars.len() && is_python_space(chars[j]) {
                    j += 1;
                }
            }
        }
        // Optional opening quote around key
        if j < chars.len() && (chars[j] == '"' || chars[j] == '\'') {
            j += 1;
        }
        let key_start = j;
        while j < chars.len() && (chars[j].is_ascii_alphanumeric() || chars[j] == '_') {
            j += 1;
        }
        let key: String = chars[key_start..j].iter().collect();
        if is_cred_key_part(&key) {
            if j < chars.len() && (chars[j] == '"' || chars[j] == '\'') {
                j += 1;
            }
            while j < chars.len() && (chars[j] == ' ' || chars[j] == '\t') {
                j += 1;
            }
            if j < chars.len() && (chars[j] == '=' || chars[j] == ':') {
                j += 1;
                while j < chars.len() && (chars[j] == ' ' || chars[j] == '\t') {
                    j += 1;
                }
                if j < chars.len() && (chars[j] == '"' || chars[j] == '\'') {
                    j += 1;
                    let val_start = j;
                    while j < chars.len() && !matches!(chars[j], '"' | '\'' | '\r' | '\n') {
                        j += 1;
                    }
                    let val_len = j - val_start;
                    if j < chars.len() && (chars[j] == '"' || chars[j] == '\'') && val_len >= 6 {
                        let val: String = chars[val_start..j].iter().collect();
                        if !is_non_secret_key_name(&key) && !is_benign_credential_rhs(&val, 6) {
                            return true;
                        }
                    }
                }
            }
        }
        i += 1;
    }
    false
}

fn has_unquoted_inline_credential(text: &str) -> bool {
    let lines: Vec<&str> = text.split('\n').collect();
    for (line_idx, &raw_line) in lines.iter().enumerate() {
        let line = if line_idx + 1 < lines.len() {
            raw_line.strip_suffix('\r').unwrap_or(raw_line)
        } else {
            raw_line
        };
        let chars: Vec<char> = line.chars().collect();
        let mut idx = 0usize;
        while idx < chars.len() && matches!(chars[idx], ' ' | '\t') {
            idx += 1;
        }
        if idx + 7 <= chars.len() {
            let maybe_export: String = chars[idx..idx + 6].iter().collect();
            if maybe_export.eq_ignore_ascii_case("export") && matches!(chars[idx + 6], ' ' | '\t') {
                idx += 6;
                while idx < chars.len() && matches!(chars[idx], ' ' | '\t') {
                    idx += 1;
                }
            }
        }
        let key_start = idx;
        while idx < chars.len() && (chars[idx].is_ascii_alphanumeric() || chars[idx] == '_') {
            idx += 1;
        }
        if idx == key_start {
            continue;
        }
        let key: String = chars[key_start..idx].iter().collect();
        if !is_cred_key_part(&key) {
            continue;
        }
        while idx < chars.len() && matches!(chars[idx], ' ' | '\t') {
            idx += 1;
        }
        if idx >= chars.len() || !matches!(chars[idx], '=' | ':') {
            continue;
        }
        idx += 1;
        while idx < chars.len() && matches!(chars[idx], ' ' | '\t') {
            idx += 1;
        }
        let val_start = idx;
        while idx < chars.len()
            && !is_python_space(chars[idx])
            && !matches!(
                chars[idx],
                '#' | '"' | '\'' | '\r' | '\n' | '(' | ')' | ';' | ',' | '[' | ']' | '{' | '}'
            )
        {
            idx += 1;
        }
        if idx - val_start < 6 {
            continue;
        }
        let val: String = chars[val_start..idx].iter().collect();
        while idx < chars.len() && matches!(chars[idx], ' ' | '\t') {
            idx += 1;
        }
        if idx < chars.len() && (chars[idx] != '#' || chars[idx..].contains(&'\r')) {
            continue;
        }
        if !is_non_secret_key_name(&key) && is_literal_like_unquoted_rhs(&val) {
            return true;
        }
    }
    false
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
    if has_quoted_inline_credential(text) {
        return Some("inline_secret_assignment");
    }
    if is_config_file_for_unquoted_secrets(file_path) && has_unquoted_inline_credential(text) {
        return Some("inline_secret_assignment");
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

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

    #[test]
    fn test_github_and_slack_token_detection_runtime_constructed() {
        let gh = ["ghp_", "abcdefghijklmnopqrstuvwxyz0123456789"].concat();
        assert_eq!(
            scan_secret_content(&format!("token = \"{}\"", gh), Some("app.py")),
            Some("github_token")
        );

        let slack = ["xoxb-", "1234567890", "-abcdefghijkl"].concat();
        assert_eq!(
            scan_secret_content(&slack, Some("config.env")),
            Some("slack_token")
        );
    }
}
