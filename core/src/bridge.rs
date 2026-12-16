//! Slice 3: Inter-Process Communication (IPC) Bridge for `pai-core`.
//!
//! Provides a stateless JSON-in/JSON-out bridge accessible via `--bridge` and `--json-bridge`,
//! and a persistent newline-delimited JSON (NDJSON) worker mode via `--bridge-stream`.
//! Reads requests from stdin and writes responses to stdout.
//! Enforces:
//! - 16 MiB request size cap (fail-closed before parsing)
//! - Strict JSON parse rejecting duplicate object keys and unbounded nesting
//! - Strongly-typed schemas with `#[serde(deny_unknown_fields)]` rejecting unknown fields
//! - Mandatory fields on security primitives (no permissive defaulting)
//! - Numeric range checks (e.g. positive bounded `max_line_length`)

#![forbid(unsafe_code)]

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::io::{self, BufRead, BufReader, BufWriter, Read, Write};

use crate::ed25519;
use crate::ingest::{
    defang_envelope_markers, get_ingest_limits, ingest_file, ingest_folder, is_junk_dir,
    is_secret_file, sanitize_header, sanitize_terminal_output, sanitize_text_content,
    scan_secret_content, wrap_untrusted_envelope,
};
use crate::updater::{self, TrustConfig};
use crate::verify_loop::{
    decode_envelope_json, decode_value, encode_value, extract_example_assertions,
    parse_strict_json, verify_verdict_frame,
};

pub const MAX_REQUEST_BYTES: usize = 16 * 1024 * 1024; // 16 MiB

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct BridgeResponse {
    pub status: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub result: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error_type: Option<String>,
}

impl BridgeResponse {
    pub fn ok(result: Value) -> Self {
        Self {
            status: "ok".into(),
            result: Some(result),
            error: None,
            error_type: None,
        }
    }

    pub fn err(err_msg: impl Into<String>, err_type: impl Into<String>) -> Self {
        Self {
            status: "error".into(),
            result: None,
            error: Some(err_msg.into()),
            error_type: Some(err_type.into()),
        }
    }
}

fn default_max_line_length() -> usize {
    4096
}

fn default_max_file_size() -> usize {
    1_048_576
}

fn default_max_total_bytes() -> usize {
    10_485_760
}

fn default_max_file_count() -> usize {
    500
}

fn default_max_depth() -> usize {
    10
}

fn default_max_rejections_per_reason() -> usize {
    20
}

fn default_max_total_rejections() -> usize {
    500
}

#[derive(Debug, Deserialize)]
#[serde(tag = "op")]
#[serde(deny_unknown_fields)]
pub enum BridgeRequest {
    #[serde(rename = "handshake")]
    Handshake {},

    #[serde(rename = "get_ingest_limits")]
    GetIngestLimits {},

    #[serde(rename = "is_secret_file")]
    IsSecretFile { path: String },

    #[serde(rename = "is_junk_dir")]
    IsJunkDir { dirname: String },

    #[serde(rename = "scan_secret_content")]
    ScanSecretContent {
        text: String,
        #[serde(default)]
        file_path: Option<String>,
    },

    #[serde(rename = "sanitize_terminal_output")]
    SanitizeTerminalOutput { text: String },

    #[serde(rename = "sanitize_text_content")]
    SanitizeTextContent {
        text: String,
        #[serde(default = "default_max_line_length")]
        max_line_length: usize,
    },

    #[serde(rename = "sanitize_header")]
    SanitizeHeader { header: String },

    #[serde(rename = "defang_envelope_markers")]
    DefangEnvelopeMarkers {
        text: String,
        #[serde(default)]
        nonce: Option<String>,
    },

    #[serde(rename = "wrap_untrusted_envelope")]
    WrapUntrustedEnvelope {
        #[serde(alias = "text")]
        content: String,
        #[serde(default)]
        header: Option<String>,
        nonce: String,
    },

    #[serde(rename = "decode_envelope_json")]
    DecodeEnvelopeJson { raw_json: String },

    #[serde(rename = "decode_value")]
    DecodeValue { envelope: Value },

    #[serde(rename = "verify_verdict_frame")]
    VerifyVerdictFrame {
        comb_out: String,
        parent_nonce: String,
        parent_hmac_key: String,
        #[serde(default)]
        expected_test_ids: Vec<String>,
        exit_code: i32,
        res_status: String,
        #[serde(default)]
        expected_test_hash: Option<String>,
    },

    #[serde(rename = "extract_example_assertions")]
    ExtractExampleAssertions {
        prompt: String,
        #[serde(default)]
        entry_point: Option<String>,
    },

    #[serde(rename = "verify_ed25519")]
    VerifyEd25519 {
        public_key_hex: String,
        message_hex: String,
        signature_hex: String,
    },

    #[serde(rename = "verify_release")]
    VerifyRelease {
        release_dir: String,
        trust_root_json: String,
        expected_product: String,
        #[serde(default)]
        check_rollback: bool,
        #[serde(default)]
        highest_seen_version: Option<String>,
    },

    #[serde(rename = "ingest_file")]
    IngestFile {
        file_path: String,
        #[serde(default)]
        root_path: Option<String>,
        #[serde(default = "default_max_file_size")]
        max_file_size: usize,
        #[serde(default = "default_max_line_length")]
        max_line_length: usize,
        #[serde(default)]
        deny_patterns: Option<Vec<String>>,
    },

    #[serde(rename = "ingest_folder")]
    IngestFolder {
        folder_path: String,
        #[serde(default = "default_max_file_size")]
        max_file_size: usize,
        #[serde(default = "default_max_total_bytes")]
        max_total_bytes: usize,
        #[serde(default = "default_max_file_count")]
        max_file_count: usize,
        #[serde(default = "default_max_depth")]
        max_depth: usize,
        #[serde(default = "default_max_line_length")]
        max_line_length: usize,
        #[serde(default)]
        deny_patterns: Option<Vec<String>>,
        #[serde(default)]
        junk_patterns: Option<Vec<String>>,
        #[serde(default)]
        include_junk: bool,
        #[serde(default = "default_max_rejections_per_reason")]
        max_rejections_per_reason: usize,
        #[serde(default = "default_max_total_rejections")]
        max_total_rejections: usize,
    },
}

fn hex_nibble(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

fn decode_hex_array<const N: usize>(s: &str) -> Option<[u8; N]> {
    if !s.is_ascii() || s.len() != N * 2 {
        return None;
    }
    let (chunks, rem) = s.as_bytes().as_chunks::<2>();
    if !rem.is_empty() {
        return None;
    }
    let mut out = [0u8; N];
    for (slot, &[hi_b, lo_b]) in out.iter_mut().zip(chunks) {
        let hi = hex_nibble(hi_b)?;
        let lo = hex_nibble(lo_b)?;
        *slot = (hi << 4) | lo;
    }
    Some(out)
}

fn decode_hex_bytes(s: &str) -> Option<Vec<u8>> {
    if !s.is_ascii() {
        return None;
    }
    let (chunks, rem) = s.as_bytes().as_chunks::<2>();
    if !rem.is_empty() {
        return None;
    }
    let mut out = Vec::with_capacity(chunks.len());
    for &[hi_b, lo_b] in chunks {
        let hi = hex_nibble(hi_b)?;
        let lo = hex_nibble(lo_b)?;
        out.push((hi << 4) | lo);
    }
    Some(out)
}

pub fn handle_typed_bridge_request(req: BridgeRequest) -> BridgeResponse {
    match req {
        BridgeRequest::Handshake {} => {
            let data = serde_json::json!({
                "crate_version": env!("CARGO_PKG_VERSION"),
                "protocol_version": 1,
                "platform": std::env::consts::OS,
                "conformance_vector_count": 92,
                "conformance_vectors_hash": env!("PAI_CONFORMANCE_VECTORS_HASH"),
            });
            BridgeResponse::ok(data)
        }

        BridgeRequest::GetIngestLimits {} => match serde_json::to_value(get_ingest_limits()) {
            Ok(v) => BridgeResponse::ok(v),
            Err(e) => {
                BridgeResponse::err(format!("Serialization error: {}", e), "SerializationError")
            }
        },

        BridgeRequest::IsSecretFile { path } => {
            BridgeResponse::ok(Value::Bool(is_secret_file(&path)))
        }

        BridgeRequest::IsJunkDir { dirname } => {
            BridgeResponse::ok(Value::Bool(is_junk_dir(&dirname)))
        }

        BridgeRequest::ScanSecretContent { text, file_path } => {
            match scan_secret_content(&text, file_path.as_deref()) {
                Some(secret_type) => BridgeResponse::ok(Value::String(secret_type.to_string())),
                None => BridgeResponse::ok(Value::Null),
            }
        }

        BridgeRequest::SanitizeTerminalOutput { text } => {
            BridgeResponse::ok(Value::String(sanitize_terminal_output(&text)))
        }

        BridgeRequest::SanitizeTextContent {
            text,
            max_line_length,
        } => {
            if max_line_length == 0 || max_line_length > 1_000_000 {
                return BridgeResponse::err(
                    "max_line_length must be between 1 and 1000000",
                    "InvalidParameter",
                );
            }
            BridgeResponse::ok(Value::String(sanitize_text_content(&text, max_line_length)))
        }

        BridgeRequest::SanitizeHeader { header } => {
            BridgeResponse::ok(Value::String(sanitize_header(&header)))
        }

        BridgeRequest::DefangEnvelopeMarkers { text, nonce } => BridgeResponse::ok(Value::String(
            defang_envelope_markers(&text, nonce.as_deref()),
        )),

        BridgeRequest::WrapUntrustedEnvelope {
            content,
            header,
            nonce,
        } => BridgeResponse::ok(Value::String(wrap_untrusted_envelope(
            &content,
            header.as_deref(),
            &nonce,
        ))),

        BridgeRequest::DecodeEnvelopeJson { raw_json } => match decode_envelope_json(&raw_json) {
            Ok(pai_val) => match encode_value(&pai_val) {
                Ok(enc_val) => BridgeResponse::ok(enc_val),
                Err(e) => BridgeResponse::err(format!("{}", e), "CodecError"),
            },
            Err(e) => BridgeResponse::err(format!("{}", e), "CodecError"),
        },

        BridgeRequest::DecodeValue { envelope } => match decode_value(&envelope) {
            Ok(pai_val) => match encode_value(&pai_val) {
                Ok(enc_val) => BridgeResponse::ok(enc_val),
                Err(e) => BridgeResponse::err(format!("{}", e), "CodecError"),
            },
            Err(e) => BridgeResponse::err(format!("{}", e), "CodecError"),
        },

        BridgeRequest::VerifyVerdictFrame {
            comb_out,
            parent_nonce,
            parent_hmac_key,
            expected_test_ids,
            exit_code,
            res_status,
            expected_test_hash,
        } => {
            let res = verify_verdict_frame(
                &comb_out,
                &parent_nonce,
                &parent_hmac_key,
                &expected_test_ids,
                exit_code,
                &res_status,
                expected_test_hash.as_deref(),
            );
            match serde_json::to_value(&res) {
                Ok(v) => BridgeResponse::ok(v),
                Err(e) => {
                    BridgeResponse::err(format!("Serialization error: {}", e), "SerializationError")
                }
            }
        }

        BridgeRequest::ExtractExampleAssertions {
            prompt,
            entry_point,
        } => {
            let stmts = extract_example_assertions(&prompt, entry_point.as_deref());
            match serde_json::to_value(&stmts) {
                Ok(v) => BridgeResponse::ok(v),
                Err(e) => {
                    BridgeResponse::err(format!("Serialization error: {}", e), "SerializationError")
                }
            }
        }

        BridgeRequest::VerifyEd25519 {
            public_key_hex,
            message_hex,
            signature_hex,
        } => {
            let pk_clean = public_key_hex.trim();
            let sig_clean = signature_hex.trim();
            let msg_clean = message_hex.trim();

            let (Some(pk), Some(sig), Some(msg)) = (
                decode_hex_array::<32>(pk_clean),
                decode_hex_array::<64>(sig_clean),
                decode_hex_bytes(msg_clean),
            ) else {
                return BridgeResponse::ok(Value::Bool(false));
            };

            let valid = ed25519::verify(&pk, &msg, &sig);
            BridgeResponse::ok(Value::Bool(valid))
        }

        BridgeRequest::VerifyRelease {
            release_dir,
            trust_root_json,
            expected_product,
            check_rollback,
            highest_seen_version,
        } => {
            let trust_config: TrustConfig = match serde_json::from_str(&trust_root_json) {
                Ok(c) => c,
                Err(e) => {
                    return BridgeResponse::err(
                        format!("Invalid trust configuration: {}", e),
                        "InvalidTrustConfig",
                    )
                }
            };

            if let Err(e) = updater::validate_trust_config(&trust_config) {
                return BridgeResponse::err(e.0, "InvalidTrustConfig");
            }

            match updater::verify_release(
                std::path::Path::new(&release_dir),
                &trust_config,
                &expected_product,
                check_rollback,
                highest_seen_version.as_deref(),
            ) {
                Ok(verified) => match serde_json::to_value(&verified) {
                    Ok(v) => BridgeResponse::ok(v),
                    Err(e) => BridgeResponse::err(
                        format!("Serialization error: {}", e),
                        "SerializationError",
                    ),
                },
                Err(e) => BridgeResponse::err(e.0, "UpdateRejected"),
            }
        }

        BridgeRequest::IngestFile {
            file_path,
            root_path,
            max_file_size,
            max_line_length,
            deny_patterns,
        } => {
            if max_line_length == 0 || max_line_length > 1_000_000 {
                return BridgeResponse::err(
                    "max_line_length must be between 1 and 1000000",
                    "InvalidParameter",
                );
            }
            if max_file_size == 0 || max_file_size > 100_000_000 {
                return BridgeResponse::err(
                    "max_file_size must be between 1 and 100000000",
                    "InvalidParameter",
                );
            }
            let (item, rej) = ingest_file(
                &file_path,
                root_path.as_deref(),
                max_file_size,
                max_line_length,
                deny_patterns.as_deref(),
            );
            let res = serde_json::json!({
                "item": item,
                "rejection": rej,
            });
            BridgeResponse::ok(res)
        }

        BridgeRequest::IngestFolder {
            folder_path,
            max_file_size,
            max_total_bytes,
            max_file_count,
            max_depth,
            max_line_length,
            deny_patterns,
            junk_patterns,
            include_junk,
            max_rejections_per_reason,
            max_total_rejections,
        } => {
            if max_line_length == 0 || max_line_length > 1_000_000 {
                return BridgeResponse::err(
                    "max_line_length must be between 1 and 1000000",
                    "InvalidParameter",
                );
            }
            if max_file_size == 0 || max_file_size > 100_000_000 {
                return BridgeResponse::err(
                    "max_file_size must be between 1 and 100000000",
                    "InvalidParameter",
                );
            }
            if max_total_bytes == 0 || max_total_bytes > 1_000_000_000 {
                return BridgeResponse::err(
                    "max_total_bytes must be between 1 and 1000000000",
                    "InvalidParameter",
                );
            }
            if max_file_count == 0 || max_file_count > 1_000_000 {
                return BridgeResponse::err(
                    "max_file_count must be between 1 and 1000000",
                    "InvalidParameter",
                );
            }
            if max_depth == 0 || max_depth > 64 {
                return BridgeResponse::err(
                    "max_depth must be between 1 and 64",
                    "InvalidParameter",
                );
            }
            if max_rejections_per_reason == 0 || max_rejections_per_reason > 10_000 {
                return BridgeResponse::err(
                    "max_rejections_per_reason must be between 1 and 10000",
                    "InvalidParameter",
                );
            }
            if max_total_rejections == 0 || max_total_rejections > 50_000 {
                return BridgeResponse::err(
                    "max_total_rejections must be between 1 and 50000",
                    "InvalidParameter",
                );
            }
            let report = ingest_folder(
                &folder_path,
                max_file_size,
                max_total_bytes,
                max_file_count,
                max_depth,
                max_line_length,
                deny_patterns.as_deref(),
                junk_patterns.as_deref(),
                include_junk,
                max_rejections_per_reason,
                max_total_rejections,
            );
            match serde_json::to_value(report) {
                Ok(v) => BridgeResponse::ok(v),
                Err(e) => {
                    BridgeResponse::err(format!("Serialization error: {}", e), "SerializationError")
                }
            }
        }
    }
}

pub fn handle_raw_bridge_request(raw_json: &str) -> BridgeResponse {
    let strict_parsed =
        match parse_strict_json(raw_json, MAX_REQUEST_BYTES, 64, 100_000, None, true) {
            Ok(sj) => sj,
            Err(err) => {
                return BridgeResponse::err(
                    format!("Invalid request JSON: {}", err),
                    "JsonParseError",
                );
            }
        };

    let value = match strict_parsed.to_serde_value() {
        Ok(v) => v,
        Err(err) => {
            return BridgeResponse::err(
                format!("JSON conversion error: {}", err),
                "JsonParseError",
            );
        }
    };

    let req: BridgeRequest = match serde_json::from_value(value) {
        Ok(r) => r,
        Err(err) => {
            return BridgeResponse::err(
                format!("Invalid request schema: {}", err),
                "InvalidRequest",
            );
        }
    };

    handle_typed_bridge_request(req)
}

fn should_dispatch_ndjson(input_str: &str, non_empty_lines: &[&str]) -> bool {
    if non_empty_lines.len() <= 1 {
        return false;
    }
    if !input_str.starts_with('{') {
        return true;
    }
    // Preserve single pretty-printed JSON objects when the entire input parses as one valid JSON value.
    if parse_strict_json(input_str, MAX_REQUEST_BYTES, 64, 100_000, None, true).is_ok() {
        return false;
    }
    // Route multi-line batches to NDJSON whenever at least one line is a standalone JSON object,
    // so mixed valid/malformed NDJSON records report per-line errors without blocking other lines.
    non_empty_lines.iter().any(|line| {
        line.starts_with('{')
            && match parse_strict_json(line, MAX_REQUEST_BYTES, 64, 100_000, None, true) {
                Ok(_) => true,
                Err(err) => err.contains("Duplicate key"),
            }
    })
}

pub fn run_bridge_with_io<R: Read, W: Write>(
    mut reader: R,
    mut writer: W,
) -> Result<(), Box<dyn std::error::Error>> {
    let mut input_bytes = Vec::new();
    reader
        .by_ref()
        .take((MAX_REQUEST_BYTES + 1) as u64)
        .read_to_end(&mut input_bytes)?;

    if input_bytes.len() > MAX_REQUEST_BYTES {
        let resp = BridgeResponse::err(
            "Request input exceeds maximum limit of 16 MiB",
            "RequestTooLarge",
        );
        writeln!(writer, "{}", serde_json::to_string(&resp)?)?;
        return Ok(());
    }

    let input_str = match std::str::from_utf8(&input_bytes) {
        Ok(s) => s.trim(),
        Err(e) => {
            let resp = BridgeResponse::err(
                format!("Request input is not valid UTF-8: {}", e),
                "InvalidEncoding",
            );
            writeln!(writer, "{}", serde_json::to_string(&resp)?)?;
            return Ok(());
        }
    };

    if input_str.is_empty() {
        return Ok(());
    }

    let non_empty_lines: Vec<&str> = input_str
        .lines()
        .map(str::trim)
        .filter(|l| !l.is_empty())
        .collect();

    if !should_dispatch_ndjson(input_str, &non_empty_lines) {
        let resp = handle_raw_bridge_request(input_str);
        writeln!(writer, "{}", serde_json::to_string(&resp)?)?;
        return Ok(());
    }

    for line in non_empty_lines {
        let resp = handle_raw_bridge_request(line);
        writeln!(writer, "{}", serde_json::to_string(&resp)?)?;
    }
    Ok(())
}

pub fn run_bridge() -> Result<(), Box<dyn std::error::Error>> {
    let stdin = io::stdin();
    let stdout = io::stdout();
    run_bridge_with_io(stdin.lock(), stdout.lock())
}

/// Processes newline-delimited JSON (NDJSON) bridge requests from `reader` and writes
/// one compact JSON response line per request to `writer`, flushing immediately after each frame.
/// Enforces a hard `MAX_REQUEST_BYTES` (16 MiB) per-frame cap and exits fail-closed if exceeded
/// to prevent framing desynchronization.
pub fn run_bridge_stream_io<R: BufRead, W: Write>(
    reader: &mut R,
    writer: &mut W,
) -> Result<(), Box<dyn std::error::Error>> {
    let mut buf: Vec<u8> = Vec::with_capacity(4096);
    loop {
        buf.clear();
        if buf.capacity() > 1024 * 1024 {
            buf.shrink_to(64 * 1024);
        }

        let bytes_read = reader
            .by_ref()
            .take((MAX_REQUEST_BYTES + 2) as u64)
            .read_until(b'\n', &mut buf)?;

        if bytes_read == 0 {
            break;
        }

        if buf.ends_with(b"\n") {
            buf.pop();
            if buf.ends_with(b"\r") {
                buf.pop();
            }
        }

        if buf.len() > MAX_REQUEST_BYTES {
            let resp = BridgeResponse::err(
                "Request input exceeds maximum limit of 16 MiB",
                "RequestTooLarge",
            );
            let json_line = serde_json::to_string(&resp)?;
            writer.write_all(json_line.as_bytes())?;
            writer.write_all(b"\n")?;
            writer.flush()?;
            return Ok(());
        }

        let line_str = match std::str::from_utf8(&buf) {
            Ok(s) => s.trim(),
            Err(e) => {
                let resp = BridgeResponse::err(
                    format!("Request input is not valid UTF-8: {}", e),
                    "InvalidEncoding",
                );
                let json_line = serde_json::to_string(&resp)?;
                writer.write_all(json_line.as_bytes())?;
                writer.write_all(b"\n")?;
                writer.flush()?;
                continue;
            }
        };

        if line_str.is_empty() {
            continue;
        }

        let resp = handle_raw_bridge_request(line_str);
        let json_line = serde_json::to_string(&resp)?;
        writer.write_all(json_line.as_bytes())?;
        writer.write_all(b"\n")?;
        writer.flush()?;
    }
    Ok(())
}

/// Persistent NDJSON stdio worker loop invoked via `--bridge-stream`.
pub fn run_bridge_stream() -> Result<(), Box<dyn std::error::Error>> {
    let stdin = io::stdin();
    let stdout = io::stdout();
    let mut reader = BufReader::new(stdin.lock());
    let mut writer = BufWriter::new(stdout.lock());
    run_bridge_stream_io(&mut reader, &mut writer)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_bridge_handshake() {
        let req = r#"{"op": "handshake"}"#;
        let resp = handle_raw_bridge_request(req);
        assert_eq!(resp.status, "ok");
        let res = resp.result.expect("result must be present");
        assert_eq!(res["protocol_version"], 1);
        assert_eq!(res["crate_version"], "0.1.0");
        assert_eq!(res["conformance_vector_count"], 92);
        assert_eq!(res["conformance_vectors_hash"].as_str().unwrap().len(), 64);
    }

    #[test]
    fn test_bridge_duplicate_keys_rejected() {
        let req = r#"{"op": "is_secret_file", "path": ".env", "path": "other"}"#;
        let resp = handle_raw_bridge_request(req);
        assert_eq!(resp.status, "error");
        assert_eq!(resp.error_type, Some("JsonParseError".to_string()));
        assert!(resp.error.unwrap().contains("Duplicate key"));
    }

    #[test]
    fn test_bridge_unknown_fields_rejected() {
        let req = r#"{"op": "is_secret_file", "path": ".env", "extra_bogus_field": true}"#;
        let resp = handle_raw_bridge_request(req);
        assert_eq!(resp.status, "error");
        assert_eq!(resp.error_type, Some("InvalidRequest".to_string()));
        assert!(resp
            .error
            .unwrap()
            .contains("unknown field `extra_bogus_field`"));
    }

    #[test]
    fn test_bridge_missing_required_fields_rejected() {
        let req = r#"{"op": "verify_verdict_frame", "comb_out": "test"}"#;
        let resp = handle_raw_bridge_request(req);
        assert_eq!(resp.status, "error");
        assert_eq!(resp.error_type, Some("InvalidRequest".to_string()));
        assert!(resp.error.unwrap().contains("missing field"));
    }

    #[test]
    fn test_bridge_string_exit_code_rejected() {
        let req = r#"{
            "op": "verify_verdict_frame",
            "comb_out": "test",
            "parent_nonce": "nonce123",
            "parent_hmac_key": "key123",
            "exit_code": "0",
            "res_status": "ok"
        }"#;
        let resp = handle_raw_bridge_request(req);
        assert_eq!(resp.status, "error");
        assert_eq!(resp.error_type, Some("InvalidRequest".to_string()));
        assert!(resp.error.unwrap().contains("invalid type: string"));
    }

    #[test]
    fn test_bridge_typo_runner_status_rejected() {
        let req = r#"{
            "op": "verify_verdict_frame",
            "comb_out": "test",
            "parent_nonce": "nonce123",
            "parent_hmac_key": "key123",
            "exit_code": 0,
            "runner_status": "ok"
        }"#;
        let resp = handle_raw_bridge_request(req);
        assert_eq!(resp.status, "error");
        assert_eq!(resp.error_type, Some("InvalidRequest".to_string()));
        assert!(resp
            .error
            .unwrap()
            .contains("unknown field `runner_status`"));
    }

    #[test]
    fn test_bridge_max_line_length_bounds() {
        let req_zero = r#"{"op": "sanitize_text_content", "text": "hello", "max_line_length": 0}"#;
        let resp_zero = handle_raw_bridge_request(req_zero);
        assert_eq!(resp_zero.status, "error");
        assert_eq!(resp_zero.error_type, Some("InvalidParameter".to_string()));

        let req_neg = r#"{"op": "sanitize_text_content", "text": "hello", "max_line_length": -5}"#;
        let resp_neg = handle_raw_bridge_request(req_neg);
        assert_eq!(resp_neg.status, "error");
        assert_eq!(resp_neg.error_type, Some("InvalidRequest".to_string()));
    }

    #[test]
    fn test_bridge_verify_release_bad_trust_root() {
        let req_bad_key = r#"{
            "op": "verify_release",
            "release_dir": ".",
            "trust_root_json": "{\"constitution_sha256\":\"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\",\"keys\":[{\"id\":\"k1\",\"public_hex\":\"d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a\"},{\"id\":\"k2\",\"public_hex\":\"bad_hex\"}]}",
            "expected_product": "pai-core",
            "check_rollback": false
        }"#;
        let resp = handle_raw_bridge_request(req_bad_key);
        assert_eq!(resp.status, "error");
        assert_eq!(resp.error_type, Some("InvalidTrustConfig".to_string()));

        let req_small_order = r#"{
            "op": "verify_release",
            "release_dir": ".",
            "trust_root_json": "{\"constitution_sha256\":\"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\",\"keys\":[{\"id\":\"k_id\",\"public_hex\":\"0100000000000000000000000000000000000000000000000000000000000000\"}]}",
            "expected_product": "pai-core",
            "check_rollback": false
        }"#;
        let resp2 = handle_raw_bridge_request(req_small_order);
        assert_eq!(resp2.status, "error");
        assert_eq!(resp2.error_type, Some("InvalidTrustConfig".to_string()));
    }

    #[test]
    fn test_run_bridge_with_io_multiline_ndjson_and_blank_lines() {
        let input = concat!(
            "{\"op\": \"handshake\"}\n",
            "\n",
            "   \n",
            "{\"op\": \"is_secret_file\", \"path\": \".env\"}\n",
            "{\"op\": \"is_secret_file\", \"path\": \"main.py\"}\n",
        );
        let mut out = Vec::new();
        run_bridge_with_io(input.as_bytes(), &mut out).unwrap();
        let output = String::from_utf8(out).unwrap();
        let lines: Vec<&str> = output.lines().collect();
        assert_eq!(
            lines.len(),
            3,
            "expected 3 NDJSON responses, got: {}",
            output
        );

        let r0: BridgeResponse = serde_json::from_str(lines[0]).unwrap();
        assert_eq!(r0.status, "ok");
        assert_eq!(r0.result.unwrap()["protocol_version"], 1);

        let r1: BridgeResponse = serde_json::from_str(lines[1]).unwrap();
        assert_eq!(r1.status, "ok");
        assert_eq!(r1.result.unwrap(), serde_json::json!(true));

        let r2: BridgeResponse = serde_json::from_str(lines[2]).unwrap();
        assert_eq!(r2.status, "ok");
        assert_eq!(r2.result.unwrap(), serde_json::json!(false));
    }

    #[test]
    fn test_run_bridge_with_io_ndjson_per_line_error_isolation() {
        let input = concat!(
            "{\"op\": \"handshake\"}\n",
            "{malformed json line\n",
            "{\"op\": \"is_secret_file\", \"path\": \".env\"}\n",
        );
        let mut out = Vec::new();
        run_bridge_with_io(input.as_bytes(), &mut out).unwrap();
        let output = String::from_utf8(out).unwrap();
        let lines: Vec<&str> = output.lines().collect();
        assert_eq!(
            lines.len(),
            3,
            "expected 3 NDJSON responses, got: {}",
            output
        );

        let r0: BridgeResponse = serde_json::from_str(lines[0]).unwrap();
        assert_eq!(r0.status, "ok");

        let r1: BridgeResponse = serde_json::from_str(lines[1]).unwrap();
        assert_eq!(r1.status, "error");
        assert_eq!(r1.error_type, Some("JsonParseError".to_string()));

        let r2: BridgeResponse = serde_json::from_str(lines[2]).unwrap();
        assert_eq!(r2.status, "ok");
        assert_eq!(r2.result.unwrap(), serde_json::json!(true));
    }

    #[test]
    fn test_run_bridge_with_io_single_pretty_printed_json() {
        let input = r#"{
  "op": "is_secret_file",
  "path": ".env"
}"#;
        let mut out = Vec::new();
        run_bridge_with_io(input.as_bytes(), &mut out).unwrap();
        let output = String::from_utf8(out).unwrap();
        let lines: Vec<&str> = output.lines().collect();
        assert_eq!(lines.len(), 1, "expected 1 response, got: {}", output);

        let r0: BridgeResponse = serde_json::from_str(lines[0]).unwrap();
        assert_eq!(r0.status, "ok");
        assert_eq!(r0.result.unwrap(), serde_json::json!(true));
    }

    #[test]
    fn test_run_bridge_with_io_request_too_large() {
        let oversized = vec![b' '; MAX_REQUEST_BYTES + 1];
        let mut out = Vec::new();
        run_bridge_with_io(oversized.as_slice(), &mut out).unwrap();
        let output = String::from_utf8(out).unwrap();
        let lines: Vec<&str> = output.lines().collect();
        assert_eq!(lines.len(), 1);

        let r0: BridgeResponse = serde_json::from_str(lines[0]).unwrap();
        assert_eq!(r0.status, "error");
        assert_eq!(r0.error_type, Some("RequestTooLarge".to_string()));
    }

    #[test]
    fn test_bridge_stream_multi_request_ndjson() {
        let input = concat!(
            "{\"op\":\"is_secret_file\",\"path\":\".env\"}\n",
            "\n",
            "{\"op\":\"is_secret_file\",\"path\":\"README.md\"}\r\n",
            "{\"op\":\"sanitize_header\",\"header\":\"docs/guide.md\"}\n"
        );
        let mut reader = std::io::Cursor::new(input.as_bytes());
        let mut out: Vec<u8> = Vec::new();
        run_bridge_stream_io(&mut reader, &mut out).expect("stream should succeed");

        let out_str = String::from_utf8(out).expect("valid utf8 output");
        let lines: Vec<&str> = out_str.lines().collect();
        assert_eq!(lines.len(), 3);

        let r0: BridgeResponse = serde_json::from_str(lines[0]).unwrap();
        assert_eq!(r0.status, "ok");
        assert_eq!(r0.result, Some(Value::Bool(true)));

        let r1: BridgeResponse = serde_json::from_str(lines[1]).unwrap();
        assert_eq!(r1.status, "ok");
        assert_eq!(r1.result, Some(Value::Bool(false)));

        let r2: BridgeResponse = serde_json::from_str(lines[2]).unwrap();
        assert_eq!(r2.status, "ok");
        assert_eq!(r2.result, Some(Value::String("docs/guide.md".to_string())));
    }

    #[test]
    fn test_bridge_stream_oversized_frame_fail_closed() {
        // Frame exceeding 16 MiB followed by a valid frame; worker must reject the oversized frame
        // and immediately exit without processing subsequent frames.
        let mut input = vec![b'a'; MAX_REQUEST_BYTES + 16];
        input.push(b'\n');
        input.extend_from_slice(b"{\"op\":\"is_secret_file\",\"path\":\".env\"}\n");

        let mut reader = std::io::Cursor::new(input);
        let mut out: Vec<u8> = Vec::new();
        run_bridge_stream_io(&mut reader, &mut out).expect("stream should return Ok after error");

        let out_str = String::from_utf8(out).expect("valid utf8 output");
        let lines: Vec<&str> = out_str.lines().collect();
        assert_eq!(
            lines.len(),
            1,
            "worker must exit fail-closed after oversized frame"
        );

        let resp: BridgeResponse = serde_json::from_str(lines[0]).unwrap();
        assert_eq!(resp.status, "error");
        assert_eq!(resp.error_type, Some("RequestTooLarge".to_string()));
    }

    #[test]
    fn test_bridge_stream_invalid_utf8_handled() {
        let mut input: Vec<u8> = Vec::new();
        input.extend_from_slice(&[0xff, 0xfe, b'\n']);
        input.extend_from_slice(b"{\"op\":\"is_secret_file\",\"path\":\".env\"}\n");

        let mut reader = std::io::Cursor::new(input);
        let mut out: Vec<u8> = Vec::new();
        run_bridge_stream_io(&mut reader, &mut out).expect("stream should succeed");

        let out_str = String::from_utf8(out).expect("valid utf8 output");
        let lines: Vec<&str> = out_str.lines().collect();
        assert_eq!(lines.len(), 2);

        let r0: BridgeResponse = serde_json::from_str(lines[0]).unwrap();
        assert_eq!(r0.status, "error");
        assert_eq!(r0.error_type, Some("InvalidEncoding".to_string()));

        let r1: BridgeResponse = serde_json::from_str(lines[1]).unwrap();
        assert_eq!(r1.status, "ok");
        assert_eq!(r1.result, Some(Value::Bool(true)));
    }

    #[test]
    fn test_bridge_stream_clean_eof_shutdown() {
        let mut reader = std::io::Cursor::new(b"".as_slice());
        let mut out: Vec<u8> = Vec::new();
        run_bridge_stream_io(&mut reader, &mut out).expect("empty EOF should exit cleanly");
        assert!(out.is_empty());
    }

    #[test]
    fn test_verify_ed25519_non_ascii_hex_returns_false_without_panic() {
        let valid_pk = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a";
        let valid_sig = "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b";

        // 64 UTF-8 bytes with multi-byte character straddling byte boundary (1 + 3 + 60 = 64)
        let non_ascii_pk_64 = format!("a€{}", "0".repeat(60));
        assert_eq!(non_ascii_pk_64.len(), 64);
        let resp_pk = handle_typed_bridge_request(BridgeRequest::VerifyEd25519 {
            public_key_hex: non_ascii_pk_64,
            message_hex: "".to_string(),
            signature_hex: valid_sig.to_string(),
        });
        assert_eq!(resp_pk.status, "ok");
        assert_eq!(resp_pk.result, Some(Value::Bool(false)));

        // 128 UTF-8 bytes with multi-byte character straddling byte boundary (1 + 3 + 124 = 128)
        let non_ascii_sig_128 = format!("a€{}", "0".repeat(124));
        assert_eq!(non_ascii_sig_128.len(), 128);
        let resp_sig = handle_typed_bridge_request(BridgeRequest::VerifyEd25519 {
            public_key_hex: valid_pk.to_string(),
            message_hex: "".to_string(),
            signature_hex: non_ascii_sig_128,
        });
        assert_eq!(resp_sig.status, "ok");
        assert_eq!(resp_sig.result, Some(Value::Bool(false)));

        // Even-length multi-byte UTF-8 message_hex (1 + 3 = 4 bytes)
        let non_ascii_msg = "a€".to_string();
        assert_eq!(non_ascii_msg.len(), 4);
        let resp_msg = handle_typed_bridge_request(BridgeRequest::VerifyEd25519 {
            public_key_hex: valid_pk.to_string(),
            message_hex: non_ascii_msg,
            signature_hex: valid_sig.to_string(),
        });
        assert_eq!(resp_msg.status, "ok");
        assert_eq!(resp_msg.result, Some(Value::Bool(false)));

        // Also verify --bridge-stream survives non-ASCII VerifyEd25519 and handles follow-up request
        let stream_input = format!(
            "{{\"op\":\"verify_ed25519\",\"public_key_hex\":\"a€{}\",\"message_hex\":\"a€\",\"signature_hex\":\"a€{}\"}}\n{{\"op\":\"is_secret_file\",\"path\":\".env\"}}\n",
            "0".repeat(60),
            "0".repeat(124)
        );
        let mut reader = std::io::Cursor::new(stream_input.as_bytes());
        let mut out: Vec<u8> = Vec::new();
        run_bridge_stream_io(&mut reader, &mut out).expect("stream should survive non-ASCII hex");
        let out_str = String::from_utf8(out).expect("valid utf8");
        let lines: Vec<&str> = out_str.lines().collect();
        assert_eq!(lines.len(), 2);
        let r0: BridgeResponse = serde_json::from_str(lines[0]).unwrap();
        assert_eq!(r0.status, "ok");
        assert_eq!(r0.result, Some(Value::Bool(false)));
        let r1: BridgeResponse = serde_json::from_str(lines[1]).unwrap();
        assert_eq!(r1.status, "ok");
        assert_eq!(r1.result, Some(Value::Bool(true)));
    }
}
