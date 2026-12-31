//! Verify-Loop Frame, HMAC-SHA256 Authentication, Tagged Value Codec,
//! and Canonical Example Extraction (Phase 2 Slice 2 / ADR-011)
//!
//! Provides a pure safe (`#![forbid(unsafe_code)]`), deterministic Rust port of:
//! - `get_codec_policy`, `encode_value`, `decode_value`, `decode_envelope_json` (`research/value_codec.py`)
//! - `format_authenticated_verdict_frame`, `verify_verdict_frame` (`research/verify_loop.py`)
//! - `extract_example_assertions` (`research/verify_loop.py`)
//!
//! Security & Reliability Invariants:
//! 1. `#![forbid(unsafe_code)]` and zero unchecked byte-slice indexing on strings.
//! 2. Constant-time HMAC-SHA256 verification (`constant_time_eq`).
//! 3. Strict resource bounds on all untrusted inputs:
//!    - Stream size <= 1 MiB (`MAX_VERDICT_STREAM_BYTES`), frame payload <= 256 KiB (`MAX_VERDICT_FRAME_BYTES`),
//!      encoded envelope JSON <= 1 MiB (`MAX_ENCODED_JSON_BYTES`).
//!    - Recursion depth <= 32 (`MAX_RECURSION_DEPTH`).
//!    - Collection length <= 1,000 (`MAX_COLLECTION_LENGTH`).
//!    - Total item/node count <= 50,000 (`MAX_ITEM_COUNT`).
//!    - Signed 64-bit integer bounds (`[i64::MIN, i64::MAX]`).
//!    - Strict 2-key codec envelope (`{"t", "v"}`), duplicate dict/set/frozenset/JSON-object keys rejected.

#![forbid(unsafe_code)]

pub const MAX_RECURSION_DEPTH: usize = 32;
pub const MAX_COLLECTION_LENGTH: usize = 1_000;
pub const MAX_ITEM_COUNT: usize = 50_000;
pub const MAX_ENCODED_JSON_BYTES: usize = 1_048_576;
pub const MAX_VERDICT_STREAM_BYTES: usize = 1_048_576;
pub const MAX_VERDICT_FRAME_BYTES: usize = 262_144;
pub const MAX_VERDICT_COUNT_VALUE: i64 = 1_000_000;
pub const MAX_EXTRACTED_STATEMENTS: usize = 50;
pub const MIN_INT64: i64 = i64::MIN;
pub const MAX_INT64: i64 = i64::MAX;

const MAX_RAW_JSON_DEPTH: usize = 128;
const MAX_RAW_JSON_NODES: usize = 200_000;

pub const VERDICT_START_MARKER: &str = "---PAI_VERDICT_START---";
pub const VERDICT_END_MARKER: &str = "---PAI_VERDICT_END---";

mod codec;
mod crypto_float;
mod examples;
mod policy;
mod py_lexer;
mod py_parser;
mod strict_json;
mod verdict;

pub use codec::{
    base64_decode_strict, base64_encode, decode_envelope_json, decode_value, decode_value_strict,
    encode_value, encode_value_strict, python_key_eq, PaiValue,
};
pub use crypto_float::{
    constant_time_eq, format_python_float, hex_encode, hmac_sha256, sha256, Sha256Hasher,
};
pub use examples::extract_example_assertions;
pub use policy::{get_codec_policy, CodecError, CodecPolicy};
pub use strict_json::{parse_strict_json, StrictJson};
pub use verdict::{
    format_authenticated_verdict_frame, verify_verdict_frame, VerdictVerificationResult,
};

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_prng::XorShift64;

    #[test]
    fn test_no_panic_random_bytes_and_json_property() {
        let mut rng = XorShift64::new(0x2026_1012_dead_beef);
        let alphabet: &[&str] = &[
            "{",
            "}",
            "[",
            "]",
            "\"",
            ":",
            ",",
            "t",
            "v",
            "int",
            "float",
            "str",
            "bytes",
            "list",
            "tuple",
            "set",
            "frozenset",
            "dict",
            "none",
            "bool",
            "true",
            "false",
            "null",
            "nan",
            "inf",
            "-inf",
            "0",
            "-1",
            "9223372036854775807",
            "-9223372036854775808",
            "9223372036854775808",
            "-9223372036854775809",
            "1e500",
            "\\u0000",
            "\\ud800",
            "\\ud83d\\ude00",
            "සිංහල",
            "ක්\u{200d}ර",
            "---PAI_VERDICT_START---",
            "---PAI_VERDICT_END---",
            "Example:",
            "Examples:",
            "->",
            "==",
            ">=",
            "<=",
            "=",
            "(",
            ")",
            "#",
            "~",
            "approx",
            "\n",
            "\r\n",
            "\x00",
        ];

        for _ in 0..5_000 {
            let token_count = rng.next_usize(36);
            let mut s = String::new();
            for _ in 0..token_count {
                let piece = alphabet[rng.next_usize(alphabet.len())];
                s.push_str(piece);
            }

            // 1. Codec JSON parser & decoder must never panic
            let _ = decode_envelope_json(&s);

            // 2. Verdict frame verifier must never panic
            let _ = verify_verdict_frame(
                &s,
                "0123456789abcdef",
                "fedcba9876543210",
                &["test_a".to_string()],
                0,
                "ok",
                Some("aaaa"),
            );

            // 3. Canonical example extractor must never panic
            let _ = extract_example_assertions(&s, None);
            let _ = extract_example_assertions(&s, Some("solve"));

            // 4. Random raw byte buffer converted via lossy UTF-8 must never panic
            let raw_len = rng.next_usize(128);
            let mut raw_bytes = Vec::with_capacity(raw_len);
            for _ in 0..raw_len {
                raw_bytes.push((rng.next_u64() & 0xff) as u8);
            }
            let lossy = String::from_utf8_lossy(&raw_bytes);
            let _ = decode_envelope_json(&lossy);
            let _ = verify_verdict_frame(&lossy, "n", "k", &[], 1, "timeout", None);
            let _ = extract_example_assertions(&lossy, None);
        }
    }
}
