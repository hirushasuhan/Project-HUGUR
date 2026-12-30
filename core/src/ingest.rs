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

mod limits;
mod sanitize;
mod secret_scan;
mod walker;
mod win_hazards;

pub use limits::{
    get_ingest_limits, is_junk_dir, is_junk_dir_with_patterns, is_secret_file,
    is_secret_file_with_patterns, FolderIngestLimits, FolderIngestOptions, IngestLimits,
    IngestedItem, IngestionRejection, IngestionReport, DEFAULT_JUNK_DIR_PATTERNS,
    DEFAULT_MAX_DEPTH, DEFAULT_MAX_FILE_COUNT, DEFAULT_MAX_FILE_SIZE, DEFAULT_MAX_LINE_LENGTH,
    DEFAULT_MAX_REJECTIONS_PER_REASON, DEFAULT_MAX_TOTAL_BYTES, DEFAULT_MAX_TOTAL_REJECTIONS,
    DEFAULT_SECRET_DENY_PATTERNS, DEFAULT_SENSITIVE_DIRS, UNTRUSTED_BEGIN_MARKER,
    UNTRUSTED_END_MARKER,
};
pub use sanitize::{
    defang_envelope_markers, sanitize_header, sanitize_terminal_output, sanitize_text_content,
    wrap_untrusted_envelope,
};
pub use secret_scan::scan_secret_content;
pub use walker::{ingest_file, ingest_folder};
pub use win_hazards::{
    has_ads_colon, is_reserved_device_name, is_symlink_or_reparse, resolve_path_like_realpath,
    RESERVED_DEVICE_NAMES,
};

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_prng::XorShift64;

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
}
