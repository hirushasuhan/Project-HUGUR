#![forbid(unsafe_code)]

use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};

use super::crypto_float::{constant_time_eq, hex_encode, hmac_sha256};
use super::strict_json::{parse_strict_json, StrictJson};
use super::{
    MAX_COLLECTION_LENGTH, MAX_ITEM_COUNT, MAX_RECURSION_DEPTH, MAX_VERDICT_COUNT_VALUE,
    MAX_VERDICT_FRAME_BYTES, MAX_VERDICT_STREAM_BYTES, VERDICT_END_MARKER, VERDICT_START_MARKER,
};

// ============================================================================
// 5. Verdict Frame Authentication & Verification (`verify_verdict_frame`)
// ============================================================================

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct VerdictVerificationResult {
    pub passed: bool,
    pub status: String,
    pub error_type: Option<String>,
    pub discovered: i64,
    pub executed: i64,
    pub failed: i64,
    pub errors: i64,
}

impl VerdictVerificationResult {
    fn fail_result(
        status: &str,
        error_type: Option<&str>,
        discovered: i64,
        executed: i64,
        failed: i64,
        errors: i64,
    ) -> Self {
        Self {
            passed: false,
            status: status.to_string(),
            error_type: error_type.map(|s| s.to_string()),
            discovered,
            executed,
            failed,
            errors,
        }
    }
}

/// Signs a verdict payload `StrictJson::Object` using HMAC-SHA256 over canonical sorted-keys JSON
/// and wraps it in `---PAI_VERDICT_START---` / `---PAI_VERDICT_END---`.
pub fn format_authenticated_verdict_frame(
    verdict_payload: &BTreeMap<String, StrictJson>,
    hmac_key: &str,
) -> String {
    let mut without_mac = BTreeMap::new();
    for (k, v) in verdict_payload {
        if k != "mac" {
            without_mac.insert(k.clone(), v.clone());
        }
    }
    let canonical_json = StrictJson::Object(without_mac.clone()).to_python_canonical_json();
    let mac_sig = hex_encode(&hmac_sha256(hmac_key.as_bytes(), canonical_json.as_bytes()));
    without_mac.insert("mac".to_string(), StrictJson::Str(mac_sig));
    let signed_json = StrictJson::Object(without_mac).to_python_canonical_json();
    format!(
        "\n{}\n{}\n{}\n",
        VERDICT_START_MARKER, signed_json, VERDICT_END_MARKER
    )
}

pub(super) fn is_python_whitespace(c: char) -> bool {
    matches!(
        c,
        ' ' | '\t'
            | '\n'
            | '\r'
            | '\x0b'
            | '\x0c'
            | '\x1c'
            | '\x1d'
            | '\x1e'
            | '\x1f'
            | '\u{0085}'
            | '\u{00a0}'
            | '\u{1680}'
            | '\u{2000}'
            ..='\u{200a}' | '\u{2028}' | '\u{2029}' | '\u{202f}' | '\u{205f}' | '\u{3000}'
    )
}

pub(super) fn python_strip(s: &str) -> &str {
    s.trim_matches(is_python_whitespace)
}

fn extract_verdict_count(map: &BTreeMap<String, StrictJson>, key: &str) -> Result<i64, String> {
    match map.get(key) {
        None => Ok(0),
        Some(StrictJson::Int(v)) if (0..=MAX_VERDICT_COUNT_VALUE).contains(v) => Ok(*v),
        Some(_) => Err(format!("Invalid count field {}", key)),
    }
}

fn validate_verdict_fields(map: &BTreeMap<String, StrictJson>) -> Result<(), String> {
    for count_key in ["discovered", "executed", "passed", "failed", "errors"] {
        let _ = extract_verdict_count(map, count_key)?;
    }
    if let Some(status_v) = map.get("status") {
        if !matches!(status_v, StrictJson::Str(_)) {
            return Err("Verdict 'status' field must be a string".to_string());
        }
    }
    if let Some(mac_v) = map.get("mac") {
        if !matches!(mac_v, StrictJson::Str(_)) {
            return Err("Verdict 'mac' field must be a string".to_string());
        }
    }
    if let Some(nonce_v) = map.get("session_nonce") {
        if !matches!(nonce_v, StrictJson::Str(_) | StrictJson::Null) {
            return Err("Verdict 'session_nonce' field must be a string or null".to_string());
        }
    }
    if let Some(hash_v) = map.get("test_hash") {
        if !matches!(hash_v, StrictJson::Str(_) | StrictJson::Null) {
            return Err("Verdict 'test_hash' field must be a string or null".to_string());
        }
    }
    if let Some(ids_v) = map.get("executed_test_ids") {
        match ids_v {
            StrictJson::Array(arr) => {
                if arr.iter().any(|x| !matches!(x, StrictJson::Str(_))) {
                    return Err("Verdict 'executed_test_ids' elements must be strings".to_string());
                }
            }
            _ => return Err("Verdict 'executed_test_ids' must be an array".to_string()),
        }
    }
    if let Some(failures_v) = map.get("failures") {
        match failures_v {
            StrictJson::Array(arr) => {
                for item in arr {
                    match item {
                        StrictJson::Object(fmap) => {
                            if let Some(tval) = fmap.get("type") {
                                if !matches!(tval, StrictJson::Str(_) | StrictJson::Null) {
                                    return Err(
                                        "Failure entry 'type' must be a string or null".to_string()
                                    );
                                }
                            }
                        }
                        _ => return Err("Verdict 'failures' elements must be objects".to_string()),
                    }
                }
            }
            _ => return Err("Verdict 'failures' must be an array".to_string()),
        }
    }
    Ok(())
}

/// Verifies a driver stdout stream containing an authenticated verdict frame (ADR-011 H2/H3).
pub fn verify_verdict_frame(
    comb_out: &str,
    parent_nonce: &str,
    parent_hmac_key: &str,
    expected_test_ids: &[String],
    exit_code: i32,
    res_status: &str,
    expected_test_hash: Option<&str>,
) -> VerdictVerificationResult {
    if comb_out.len() > MAX_VERDICT_STREAM_BYTES {
        return VerdictVerificationResult::fail_result(
            "INTEGRITY_VIOLATION",
            Some("VerdictParseError"),
            0,
            0,
            0,
            1,
        );
    }

    let start_count = comb_out.matches(VERDICT_START_MARKER).count();
    let end_count = comb_out.matches(VERDICT_END_MARKER).count();

    if start_count > 1 || end_count > 1 {
        return VerdictVerificationResult::fail_result(
            "INTEGRITY_VIOLATION",
            Some("MultipleVerdictFramesError"),
            0,
            0,
            0,
            1,
        );
    }

    if start_count != 1 || end_count != 1 {
        let status_val = if res_status == "timeout" {
            "timeout"
        } else {
            "ERROR"
        };
        return VerdictVerificationResult::fail_result(
            status_val,
            Some("DriverPreemptedError"),
            0,
            0,
            0,
            1,
        );
    }

    let start_idx = match comb_out.find(VERDICT_START_MARKER) {
        Some(idx) => idx,
        None => {
            return VerdictVerificationResult::fail_result(
                "INTEGRITY_VIOLATION",
                Some("VerdictParseError"),
                0,
                0,
                0,
                1,
            )
        }
    };
    let end_idx = match comb_out.find(VERDICT_END_MARKER) {
        Some(idx) => idx,
        None => {
            return VerdictVerificationResult::fail_result(
                "INTEGRITY_VIOLATION",
                Some("VerdictParseError"),
                0,
                0,
                0,
                1,
            )
        }
    };

    let payload_start = start_idx + VERDICT_START_MARKER.len();
    if end_idx < payload_start {
        return VerdictVerificationResult::fail_result(
            "INTEGRITY_VIOLATION",
            Some("VerdictParseError"),
            0,
            0,
            0,
            1,
        );
    }

    let raw_between = match comb_out.get(payload_start..end_idx) {
        Some(s) => python_strip(s),
        None => {
            return VerdictVerificationResult::fail_result(
                "INTEGRITY_VIOLATION",
                Some("VerdictParseError"),
                0,
                0,
                0,
                1,
            )
        }
    };

    let parsed = match parse_strict_json(
        raw_between,
        MAX_VERDICT_FRAME_BYTES,
        MAX_RECURSION_DEPTH,
        MAX_ITEM_COUNT,
        Some(MAX_COLLECTION_LENGTH),
        false,
    ) {
        Ok(StrictJson::Object(map)) => map,
        _ => {
            return VerdictVerificationResult::fail_result(
                "INTEGRITY_VIOLATION",
                Some("VerdictParseError"),
                0,
                0,
                0,
                1,
            )
        }
    };

    if validate_verdict_fields(&parsed).is_err() {
        return VerdictVerificationResult::fail_result(
            "INTEGRITY_VIOLATION",
            Some("VerdictParseError"),
            0,
            0,
            0,
            1,
        );
    }

    let received_mac = match parsed.get("mac") {
        Some(StrictJson::Str(s)) => s.as_str(),
        _ => "",
    };

    let mut payload_without_mac = BTreeMap::new();
    for (k, v) in &parsed {
        if k != "mac" {
            payload_without_mac.insert(k.clone(), v.clone());
        }
    }
    let canonical_json = StrictJson::Object(payload_without_mac).to_python_canonical_json();
    let expected_mac = hex_encode(&hmac_sha256(
        parent_hmac_key.as_bytes(),
        canonical_json.as_bytes(),
    ));

    let mac_valid = !received_mac.is_empty()
        && received_mac.is_ascii()
        && constant_time_eq(received_mac.as_bytes(), expected_mac.as_bytes());

    let discovered = extract_verdict_count(&parsed, "discovered").unwrap_or(0);
    let executed = extract_verdict_count(&parsed, "executed").unwrap_or(0);
    let failed_c = extract_verdict_count(&parsed, "failed").unwrap_or(0);
    let mut errors_c = extract_verdict_count(&parsed, "errors").unwrap_or(0);
    let mut status_val = match parsed.get("status") {
        Some(StrictJson::Str(s)) => s.clone(),
        _ => {
            if exit_code != 0 {
                "ERROR".to_string()
            } else {
                "PASS".to_string()
            }
        }
    };

    if status_val == "mutation_error" {
        return VerdictVerificationResult::fail_result(
            "mutation_error",
            Some("TestMutationError"),
            discovered,
            executed,
            failed_c,
            errors_c.max(1),
        );
    }

    if !mac_valid {
        return VerdictVerificationResult::fail_result(
            "INTEGRITY_VIOLATION",
            Some("InvalidHmacSignatureError"),
            discovered,
            executed,
            failed_c,
            errors_c.max(1),
        );
    }

    let session_nonce_matches = match parsed.get("session_nonce") {
        Some(StrictJson::Str(s)) => s.as_str() == parent_nonce,
        _ => false,
    };
    if !session_nonce_matches {
        return VerdictVerificationResult::fail_result(
            "INTEGRITY_VIOLATION",
            Some("InvalidNonceError"),
            discovered,
            executed,
            failed_c,
            errors_c.max(1),
        );
    }

    if let Some(exp_hash) = expected_test_hash {
        let hash_matches = match parsed.get("test_hash") {
            Some(StrictJson::Str(s)) => s.as_str() == exp_hash,
            _ => false,
        };
        if !hash_matches {
            return VerdictVerificationResult::fail_result(
                "mutation_error",
                Some("TestMutationError"),
                discovered,
                executed,
                failed_c,
                errors_c.max(1),
            );
        }
    }

    let mut executed_id_set: BTreeSet<String> = BTreeSet::new();
    if let Some(StrictJson::Array(arr)) = parsed.get("executed_test_ids") {
        for item in arr {
            if let StrictJson::Str(s) = item {
                executed_id_set.insert(s.clone());
            }
        }
    }
    let expected_id_set: BTreeSet<String> = expected_test_ids.iter().cloned().collect();

    let mut error_type: Option<String> = None;
    if !expected_id_set.is_empty() && executed_id_set != expected_id_set {
        status_val = "ERROR".to_string();
        errors_c = errors_c.max(1);
        error_type = Some("TestIdMismatchError".to_string());
    }

    if res_status == "timeout" {
        return VerdictVerificationResult {
            passed: false,
            status: "timeout".to_string(),
            error_type: Some(error_type.unwrap_or_else(|| "TimeoutError".to_string())),
            discovered,
            executed,
            failed: failed_c,
            errors: errors_c + 1,
        };
    }

    let is_pass = status_val == "PASS"
        && exit_code == 0
        && failed_c == 0
        && errors_c == 0
        && executed > 0
        && executed == discovered
        && session_nonce_matches
        && mac_valid
        && (expected_test_hash.is_none()
            || matches!(parsed.get("test_hash"), Some(StrictJson::Str(s)) if Some(s.as_str()) == expected_test_hash))
        && (expected_id_set.is_empty() || executed_id_set == expected_id_set);

    if !is_pass && error_type.is_none() {
        if let Some(StrictJson::Array(failures_l)) = parsed.get("failures") {
            if let Some(StrictJson::Object(first_fail)) = failures_l.first() {
                if let Some(StrictJson::Str(t_str)) = first_fail.get("type") {
                    error_type = Some(t_str.clone());
                }
            }
        }
    }

    VerdictVerificationResult {
        passed: is_pass,
        status: status_val,
        error_type,
        discovered,
        executed,
        failed: failed_c,
        errors: errors_c,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_verdict_frame_reversed_markers_and_duplicate_keys_rejected() {
        let reversed = "---PAI_VERDICT_END---\n{\"status\": \"PASS\"}\n---PAI_VERDICT_START---";
        let res = verify_verdict_frame(reversed, "nonce", "key", &[], 0, "ok", None);
        assert!(!res.passed);
        assert_eq!(res.status, "INTEGRITY_VIOLATION");
        assert_eq!(res.error_type.as_deref(), Some("VerdictParseError"));

        let dup_key_frame = "\n---PAI_VERDICT_START---\n{\"status\": \"FAIL\", \"status\": \"PASS\"}\n---PAI_VERDICT_END---\n";
        let res2 = verify_verdict_frame(dup_key_frame, "nonce", "key", &[], 0, "ok", None);
        assert!(!res2.passed);
        assert_eq!(res2.status, "INTEGRITY_VIOLATION");
        assert_eq!(res2.error_type.as_deref(), Some("VerdictParseError"));
    }

    #[test]
    fn test_verdict_frame_authenticated_roundtrip_and_tamper_rejection() {
        let nonce = "nonce-1234";
        let key = "test-hmac-key";
        let mut payload = BTreeMap::new();
        payload.insert(
            "session_nonce".to_string(),
            StrictJson::Str(nonce.to_string()),
        );
        payload.insert("status".to_string(), StrictJson::Str("PASS".to_string()));
        payload.insert("discovered".to_string(), StrictJson::Int(1));
        payload.insert("executed".to_string(), StrictJson::Int(1));
        payload.insert("passed".to_string(), StrictJson::Int(1));
        payload.insert("failed".to_string(), StrictJson::Int(0));
        payload.insert("errors".to_string(), StrictJson::Int(0));
        payload.insert(
            "executed_test_ids".to_string(),
            StrictJson::Array(vec![StrictJson::Str("test_1".to_string())]),
        );

        let frame = format_authenticated_verdict_frame(&payload, key);
        let ok = verify_verdict_frame(&frame, nonce, key, &["test_1".to_string()], 0, "ok", None);
        assert!(ok.passed);
        assert_eq!(ok.status, "PASS");

        // Wrong HMAC key must fail integrity check
        let tampered = verify_verdict_frame(
            &frame,
            nonce,
            "wrong-key",
            &["test_1".to_string()],
            0,
            "ok",
            None,
        );
        assert!(!tampered.passed);
        assert_eq!(tampered.status, "INTEGRITY_VIOLATION");
    }
}
