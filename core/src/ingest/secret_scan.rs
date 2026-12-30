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

/// Matches ASCII word bytes (`[A-Za-z0-9_]`), identical to Python `\w` / `\b` with `re.ASCII`.
/// Because UTF-8 continuation and multi-byte leading bytes are all `>= 0x80`, byte-level boundary
/// checks at valid UTF-8 char boundaries are exact for ASCII `\b`.
#[inline]
fn is_word_byte(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_'
}

/// Fast-path ASCII check matching `is_python_space` for bytes `< 0x80`.
#[inline]
fn is_ascii_python_space(b: u8) -> bool {
    matches!(b, b' ' | b'\t' | b'\n' | b'\r' | 0x0b | 0x0c | 0x1c..=0x1f)
}

/// Returns true if the character immediately preceding UTF-8 boundary `pos` satisfies `is_python_space`.
#[inline]
fn prev_char_is_python_space(s: &str, pos: usize) -> bool {
    if pos == 0 {
        return false;
    }
    let b = s.as_bytes()[pos - 1];
    if b < 0x80 {
        is_ascii_python_space(b)
    } else {
        s[..pos].chars().next_back().is_some_and(is_python_space)
    }
}

/// Decodes the character at UTF-8 boundary `pos` and returns `(char, utf8_byte_len)`.
#[inline]
fn next_char_at(s: &str, pos: usize) -> Option<(char, usize)> {
    let bytes = s.as_bytes();
    if pos >= bytes.len() {
        return None;
    }
    let b = bytes[pos];
    if b < 0x80 {
        Some((b as char, 1))
    } else {
        let ch = s[pos..].chars().next()?;
        Some((ch, ch.len_utf8()))
    }
}

/// Returns the UTF-8 byte length of the character starting at `pos`.
#[inline]
fn next_char_len(s: &str, pos: usize) -> usize {
    let bytes = s.as_bytes();
    if pos >= bytes.len() {
        return 0;
    }
    let b = bytes[pos];
    if b < 0x80 {
        1
    } else {
        s[pos..].chars().next().map_or(1, char::len_utf8)
    }
}

fn has_pem_private_key(text: &str) -> bool {
    if !text.contains("PRIVATE KEY-----") {
        return false;
    }
    // Constructed via compile-time `concat!` so static markers live in `.rodata`
    // (zero runtime allocation) while keeping this source file clean for `check_secrets.py`.
    const PEM_MARKERS: &[&str] = &[
        concat!("-----BEGIN ", "PRIVATE KEY-----"),
        concat!("-----BEGIN ", "RSA PRIVATE KEY-----"),
        concat!("-----BEGIN ", "DSA PRIVATE KEY-----"),
        concat!("-----BEGIN ", "EC PRIVATE KEY-----"),
        concat!("-----BEGIN ", "OPENSSH PRIVATE KEY-----"),
        concat!("-----BEGIN ", "PGP PRIVATE KEY-----"),
        concat!("-----BEGIN ", "ENCRYPTED PRIVATE KEY-----"),
    ];
    PEM_MARKERS.iter().any(|marker| text.contains(marker))
}

fn has_aws_access_key(text: &str) -> bool {
    let bytes = text.as_bytes();
    if bytes.len() < 20 || !text.contains("IA") {
        return false;
    }
    for needle in ["AKIA", "ASIA"] {
        let mut search_from = 0usize;
        while let Some(rel) = text[search_from..].find(needle) {
            let i = search_from + rel;
            search_from = i + 4;
            if i + 20 > bytes.len() {
                break;
            }
            if i > 0 && is_word_byte(bytes[i - 1]) {
                continue;
            }
            let tail_ok = bytes[i + 4..i + 20]
                .iter()
                .all(|b| b.is_ascii_digit() || b.is_ascii_uppercase());
            let after_ok = i + 20 == bytes.len() || !is_word_byte(bytes[i + 20]);
            if tail_ok && after_ok {
                return true;
            }
        }
    }
    false
}

fn has_github_token(text: &str) -> bool {
    let bytes = text.as_bytes();
    // Check (ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}\b
    if bytes.len() >= 40 && text.contains("gh") {
        for needle in ["ghp_", "gho_", "ghu_", "ghs_", "ghr_"] {
            let mut search_from = 0usize;
            while let Some(rel) = text[search_from..].find(needle) {
                let i = search_from + rel;
                search_from = i + 4;
                if i + 40 > bytes.len() {
                    break;
                }
                if i > 0 && is_word_byte(bytes[i - 1]) {
                    continue;
                }
                let tail_ok = bytes[i + 4..i + 40]
                    .iter()
                    .all(|b| b.is_ascii_alphanumeric());
                let after_ok = i + 40 == bytes.len() || !is_word_byte(bytes[i + 40]);
                if tail_ok && after_ok {
                    return true;
                }
            }
        }
    }
    // Check github_pat_[A-Za-z0-9_]{22,}\b
    const PAT_NEEDLE: &str = "github_pat_";
    if bytes.len() >= PAT_NEEDLE.len() + 22 {
        let mut search_from = 0usize;
        while let Some(rel) = text[search_from..].find(PAT_NEEDLE) {
            let i = search_from + rel;
            search_from = i + PAT_NEEDLE.len();
            if i + PAT_NEEDLE.len() + 22 > bytes.len() {
                break;
            }
            if i > 0 && is_word_byte(bytes[i - 1]) {
                continue;
            }
            let mut j = i + PAT_NEEDLE.len();
            while j < bytes.len() && is_word_byte(bytes[j]) {
                j += 1;
            }
            if j - (i + PAT_NEEDLE.len()) >= 22 {
                return true;
            }
        }
    }
    false
}

fn has_api_secret_key(text: &str) -> bool {
    let bytes = text.as_bytes();
    if bytes.len() < 23 {
        return false;
    }
    const PREFIXES: &[&[u8]] = &[b"proj-", b"ant-api03-", b""];
    let mut search_from = 0usize;
    while let Some(rel) = text[search_from..].find("sk-") {
        let i = search_from + rel;
        search_from = i + 3;
        if i + 23 > bytes.len() {
            break;
        }
        if i > 0 && is_word_byte(bytes[i - 1]) {
            continue;
        }
        let after_sk = &bytes[i + 3..];
        for &prefix in PREFIXES {
            if !after_sk.starts_with(prefix) {
                continue;
            }
            let r_bytes = &after_sk[prefix.len()..];
            let mut j = 0usize;
            while j < r_bytes.len()
                && (r_bytes[j].is_ascii_alphanumeric() || r_bytes[j] == b'_' || r_bytes[j] == b'-')
            {
                j += 1;
            }
            // Backtrack over trailing '-' if needed so the match ends at an ASCII word boundary `\b`
            while j >= 20 {
                let end_is_word = is_word_byte(r_bytes[j - 1]);
                let next_is_word = j < r_bytes.len() && is_word_byte(r_bytes[j]);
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
    if bytes.len() < 15 {
        return false;
    }
    let mut search_from = 0usize;
    while let Some(rel) = text[search_from..].find("xox") {
        let i = search_from + rel;
        search_from = i + 3;
        if i + 15 > bytes.len() {
            break;
        }
        if i > 0 && is_word_byte(bytes[i - 1]) {
            continue;
        }
        if matches!(bytes[i + 3], b'b' | b'a' | b'p' | b'r' | b's') && bytes[i + 4] == b'-' {
            let mut j = i + 5;
            while j < bytes.len() && (bytes[j].is_ascii_alphanumeric() || bytes[j] == b'-') {
                j += 1;
            }
            while j - (i + 5) >= 10 {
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
    let mut search_from = 0usize;
    while let Some(rel) = text[search_from..].find("AIza") {
        let i = search_from + rel;
        search_from = i + 4;
        if i + 39 > bytes.len() {
            break;
        }
        if i > 0 && is_word_byte(bytes[i - 1]) {
            continue;
        }
        let tail_ok = bytes[i + 4..i + 39]
            .iter()
            .all(|&b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-');
        if tail_ok {
            let end_is_word = is_word_byte(bytes[i + 38]);
            let next_is_word = i + 39 < bytes.len() && is_word_byte(bytes[i + 39]);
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
    if v.split('.').all(is_ascii_identifier) && !v.bytes().any(|b| b.is_ascii_digit()) {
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
            if bytes[idx..idx + core_bytes.len()].eq_ignore_ascii_case(core_bytes) {
                let end_idx = idx + core_bytes.len();
                let left_ok = idx == 0 || bytes[idx - 1] == b'_';
                let right_ok =
                    end_idx == bytes.len() || (bytes[end_idx] == b'_' && end_idx + 1 < bytes.len());
                if left_ok && right_ok {
                    return true;
                }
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
    const PREFIX_SCHEMES: &[&str] = &["postgres+", "postgresql+", "mysql+", "mariadb+", "mssql+"];
    let bytes = scheme.as_bytes();
    for prefix in PREFIX_SCHEMES {
        let p_bytes = prefix.as_bytes();
        if bytes.len() > p_bytes.len() && bytes[..p_bytes.len()].eq_ignore_ascii_case(p_bytes) {
            let rest = &bytes[p_bytes.len()..];
            if rest.iter().all(|&b| is_word_byte(b)) {
                return true;
            }
        }
    }
    false
}

fn has_database_url_password(text: &str) -> bool {
    let bytes = text.as_bytes();
    if bytes.len() < 10 || !text.contains('@') || !text.contains("://") {
        return false;
    }
    let mut search_from = 0usize;
    while let Some(rel) = text[search_from..].find("://") {
        let sep_idx = search_from + rel;
        let after_sep = sep_idx + 3;
        let line_end = text[after_sep..]
            .find('\n')
            .map_or(bytes.len(), |nl_rel| after_sep + nl_rel);
        if !text[after_sep..line_end].contains('@') {
            search_from = if line_end < bytes.len() {
                line_end + 1
            } else {
                bytes.len()
            };
            continue;
        }
        search_from = after_sep;

        // Walk backwards from `sep_idx` over `[A-Za-z0-9_]` to find candidate scheme starts
        let mut s1 = sep_idx;
        while s1 > 0 && is_word_byte(bytes[s1 - 1]) {
            s1 -= 1;
        }
        let mut s2_cand: Option<usize> = None;
        if s1 > 0 && bytes[s1 - 1] == b'+' {
            let mut s2 = s1 - 1;
            while s2 > 0 && is_word_byte(bytes[s2 - 1]) {
                s2 -= 1;
            }
            if s2 < s1 - 1 {
                s2_cand = Some(s2);
            }
        }
        let s1_cand = (s1 < sep_idx).then_some(s1);

        let scheme_matched = [s2_cand, s1_cand].into_iter().flatten().any(|start| {
            let word_boundary_ok = start == 0 || !is_word_byte(bytes[start - 1]);
            word_boundary_ok && is_valid_db_scheme(&text[start..sep_idx])
        });

        if !scheme_matched {
            continue;
        }

        // Parse user: `[^/\s:@\"']*:`
        let mut u = after_sep;
        while let Some((ch, ch_len)) = next_char_at(text, u) {
            if matches!(ch, '/' | ':' | '@' | '"' | '\'') || is_python_space(ch) {
                break;
            }
            u += ch_len;
        }
        if u >= bytes.len() || bytes[u] != b':' {
            continue;
        }

        // Parse pw: `[^/\s@\"']{4,}@`
        let pw_start = u + 1;
        let mut p = pw_start;
        let mut pw_char_len = 0usize;
        while let Some((ch, ch_len)) = next_char_at(text, p) {
            if matches!(ch, '/' | '@' | '"' | '\'') || is_python_space(ch) {
                break;
            }
            p += ch_len;
            pw_char_len += 1;
        }
        if p >= bytes.len() || bytes[p] != b'@' || pw_char_len < 4 {
            continue;
        }

        // Parse host: `[^/\s\"']+`
        let host_start = p + 1;
        if let Some((host_ch, _)) = next_char_at(text, host_start) {
            if !matches!(host_ch, '/' | '"' | '\'') && !is_python_space(host_ch) {
                let pw = &text[pw_start..p];
                if !is_benign_credential_rhs(pw, 4) {
                    return true;
                }
            }
        }
    }
    false
}

fn has_quoted_inline_credential(text: &str) -> bool {
    let bytes = text.as_bytes();
    let mut i = 0usize;
    while i < bytes.len() {
        let boundary_ok =
            i == 0 || matches!(bytes[i - 1], b',' | b'{') || prev_char_is_python_space(text, i);
        if !boundary_ok {
            i += next_char_len(text, i);
            continue;
        }
        let mut j = i;
        // Optional `export\s+`
        if j + 7 <= bytes.len() && bytes[j..j + 6].eq_ignore_ascii_case(b"export") {
            if let Some((ws_ch, ws_len)) = next_char_at(text, j + 6) {
                if is_python_space(ws_ch) {
                    j += 6 + ws_len;
                    while let Some((ch, ch_len)) = next_char_at(text, j) {
                        if !is_python_space(ch) {
                            break;
                        }
                        j += ch_len;
                    }
                }
            }
        }
        // Optional opening quote around key
        if j < bytes.len() && (bytes[j] == b'"' || bytes[j] == b'\'') {
            j += 1;
        }
        let key_start = j;
        while j < bytes.len() && is_word_byte(bytes[j]) {
            j += 1;
        }
        let key = &text[key_start..j];
        if is_cred_key_part(key) {
            if j < bytes.len() && (bytes[j] == b'"' || bytes[j] == b'\'') {
                j += 1;
            }
            while j < bytes.len() && (bytes[j] == b' ' || bytes[j] == b'\t') {
                j += 1;
            }
            if j < bytes.len() && (bytes[j] == b'=' || bytes[j] == b':') {
                j += 1;
                while j < bytes.len() && (bytes[j] == b' ' || bytes[j] == b'\t') {
                    j += 1;
                }
                if j < bytes.len() && (bytes[j] == b'"' || bytes[j] == b'\'') {
                    j += 1;
                    let val_start = j;
                    let mut val_char_len = 0usize;
                    while let Some((ch, ch_len)) = next_char_at(text, j) {
                        if matches!(ch, '"' | '\'' | '\r' | '\n') {
                            break;
                        }
                        j += ch_len;
                        val_char_len += 1;
                    }
                    if j < bytes.len()
                        && (bytes[j] == b'"' || bytes[j] == b'\'')
                        && val_char_len >= 6
                    {
                        let val = &text[val_start..j];
                        if !is_non_secret_key_name(key) && !is_benign_credential_rhs(val, 6) {
                            return true;
                        }
                    }
                }
            }
        }
        i += next_char_len(text, i);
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
        let mut val_char_len = 0usize;
        while let Some((ch, ch_len)) = next_char_at(line, idx) {
            if is_python_space(ch)
                || matches!(
                    ch,
                    '#' | '"' | '\'' | '\r' | '\n' | '(' | ')' | ';' | ',' | '[' | ']' | '{' | '}'
                )
            {
                break;
            }
            idx += ch_len;
            val_char_len += 1;
        }
        if val_char_len < 6 {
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

type ByteRange = (usize, usize);

/// Sorts and merges overlapping or adjacent `(start, end)` byte-offset line slice ranges.
fn merge_line_ranges(mut ranges: Vec<ByteRange>) -> Vec<ByteRange> {
    if ranges.len() <= 1 {
        return ranges;
    }
    ranges.sort_unstable();
    let mut merged: Vec<ByteRange> = Vec::with_capacity(ranges.len());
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

/// Locates occurrences of matched ASCII credential keywords in `text_lower` (which has 1:1
/// byte-offset alignment with `text` via `to_ascii_lowercase()`) and returns merged bounded
/// line slices for quoted (current line plus one preceding line for `export\n`) and unquoted
/// (current line only) inline credential verification.
fn find_credential_line_ranges(
    text: &str,
    text_lower: &str,
    matched_keywords: &[&str],
    include_unquoted: bool,
) -> (Vec<ByteRange>, Vec<ByteRange>) {
    let mut quoted_ranges: Vec<ByteRange> = Vec::new();
    let mut unquoted_ranges: Vec<ByteRange> = Vec::new();
    let text_len = text.len();

    for &kw in matched_keywords {
        let kw_len = kw.len();
        let mut search_from = 0usize;
        while let Some(rel) = text_lower[search_from..].find(kw) {
            let pos = search_from + rel;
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
                .map_or(text_len, |nl_rel| pos + kw_len + nl_rel + 1);
            quoted_ranges.push((prev_line_start, line_end));
            if include_unquoted {
                unquoted_ranges.push((cur_line_start, line_end));
            }
            search_from = pos + kw_len;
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

    let text_lower = text.to_ascii_lowercase();
    let mut matched_keywords: [&str; 15] = [""; 15];
    let mut matched_count = 0usize;
    // Group the 15 core keywords under 5 root substrings to avoid 15 full-text scans on clean files.
    const KEYWORD_GROUPS: &[(&str, &[&str])] = &[
        ("pass", &["password", "passwd"]),
        ("pwd", &["pwd"]),
        ("key", &["api_key", "apikey", "private_key"]),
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
        ("token", &["access_token", "auth_token", "refresh_token"]),
    ];
    for &(root, keywords) in KEYWORD_GROUPS {
        if !text_lower.contains(root) {
            continue;
        }
        for &kw in keywords {
            if kw == root || text_lower.contains(kw) {
                matched_keywords[matched_count] = kw;
                matched_count += 1;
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

    #[test]
    fn test_prefiltered_zero_alloc_secret_scanner_edge_cases() {
        // 1. All 7 PEM markers + negative control
        for kind in ["", "RSA ", "DSA ", "EC ", "OPENSSH ", "PGP ", "ENCRYPTED "] {
            let pem = format!("header\n-----BEGIN {}PRIVATE KEY-----\nbody", kind);
            assert_eq!(scan_secret_content(&pem, None), Some("pem_private_key"));
        }
        assert_eq!(
            scan_secret_content("-----BEGIN PUBLIC KEY-----\nPRIVATE KEY-----", None),
            None
        );

        // 2. Token patterns + word boundaries + adjacent non-ASCII
        let aws_key = ["AKIA", "IOSFODNN7EXAMPLE"].concat();
        assert_eq!(
            scan_secret_content(&format!("key={}", aws_key), None),
            Some("aws_access_key")
        );
        assert_eq!(
            scan_secret_content(&format!("prefix{}", aws_key), None),
            None
        );
        assert_eq!(
            scan_secret_content(&format!("\u{0dc3}{}", aws_key), None),
            Some("aws_access_key")
        );

        let gh_pat = ["github_pat_", &"aB1_".repeat(6)].concat();
        assert_eq!(scan_secret_content(&gh_pat, None), Some("github_token"));

        let api_key_trailing_dash = ["sk-proj-", &"AbCd1234".repeat(3), "---"].concat();
        assert_eq!(
            scan_secret_content(&api_key_trailing_dash, None),
            Some("api_secret_key")
        );

        let slack_tok = ["xoxb-", "1234567890-abc---"].concat();
        assert_eq!(scan_secret_content(&slack_tok, None), Some("slack_token"));

        let google_key = ["AIza", &"SyA1_b2-".repeat(4), "123"].concat();
        assert_eq!(
            scan_secret_content(&google_key, None),
            Some("google_api_key")
        );

        // 3. Database URLs: @ on different line (clean) vs multiple :// on same line (hit)
        let db_clean = "https://example.com/path\nuser@example.com\n";
        assert_eq!(scan_secret_content(db_clean, None), None);
        let db_same_line = [
            "http://example.com ",
            "postgresql+psycopg2://admin:",
            "S3cr3tPass99",
            "@db.internal:5432/app",
        ]
        .concat();
        assert_eq!(
            scan_secret_content(&db_same_line, None),
            Some("database_url_password")
        );

        // 4. Inline credentials: Unicode whitespace, U+0130 length-expanding, U+017F long-s, export\n
        let secret_val = ["SuperSecret99!", "_prod"].concat();
        let nbsp_line = format!("\u{00a0}export\u{00a0}password = \"{}\"\n", secret_val);
        assert_eq!(
            scan_secret_content(&nbsp_line, Some("src/auth.py")),
            Some("inline_secret_assignment")
        );
        let export_nl = format!("export\npassword = \"{}\"\n", secret_val);
        assert_eq!(
            scan_secret_content(&export_nl, Some("src/auth.py")),
            Some("inline_secret_assignment")
        );
        let long_s = format!("pas\u{017f}word = \"{}\"\n", secret_val);
        assert_eq!(scan_secret_content(&long_s, Some("src/auth.py")), None);
        let istanbul = format!(
            "{}password = \"{}\"\n",
            "\u{0130}stanbul header\n".repeat(10),
            secret_val
        );
        assert_eq!(
            scan_secret_content(&istanbul, Some("src/auth.py")),
            Some("inline_secret_assignment")
        );

        // 5. All CRED_CORE_KEYS are reachable through the grouped prefilter
        for &core_kw in CRED_CORE_KEYS {
            let line = format!("{} = \"{}\"\n", core_kw, secret_val);
            assert_eq!(
                scan_secret_content(&line, Some("app.py")),
                Some("inline_secret_assignment"),
                "core keyword {} was not detected",
                core_kw
            );
        }
    }
}
