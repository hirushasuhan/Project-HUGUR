#![forbid(unsafe_code)]

use serde::{Deserialize, Serialize};
use std::fmt;

use super::{MAX_COLLECTION_LENGTH, MAX_INT64, MAX_ITEM_COUNT, MAX_RECURSION_DEPTH, MIN_INT64};

// ============================================================================
// 1. Codec Policy & Errors
// ============================================================================

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CodecPolicy {
    pub max_recursion_depth: usize,
    pub max_collection_length: usize,
    pub max_item_count: usize,
    pub min_int64: i64,
    pub max_int64: i64,
    pub strict_envelope_keys: Vec<String>,
    pub reject_duplicate_dict_keys: bool,
    pub reject_duplicate_set_elements: bool,
    pub reject_bool_for_int_or_float: bool,
}

pub fn get_codec_policy() -> CodecPolicy {
    CodecPolicy {
        max_recursion_depth: MAX_RECURSION_DEPTH,
        max_collection_length: MAX_COLLECTION_LENGTH,
        max_item_count: MAX_ITEM_COUNT,
        min_int64: MIN_INT64,
        max_int64: MAX_INT64,
        strict_envelope_keys: vec!["t".to_string(), "v".to_string()],
        reject_duplicate_dict_keys: true,
        reject_duplicate_set_elements: true,
        reject_bool_for_int_or_float: true,
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CodecError {
    pub message: String,
}

impl CodecError {
    pub fn new(msg: impl Into<String>) -> Self {
        Self {
            message: msg.into(),
        }
    }
}

impl fmt::Display for CodecError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}", self.message)
    }
}

impl std::error::Error for CodecError {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_codec_policy_bounds_and_flags() {
        let policy = get_codec_policy();
        assert_eq!(policy.max_recursion_depth, 32);
        assert_eq!(policy.max_collection_length, 1_000);
        assert_eq!(policy.max_item_count, 50_000);
        assert_eq!(policy.min_int64, i64::MIN);
        assert_eq!(policy.max_int64, i64::MAX);
        assert_eq!(policy.strict_envelope_keys, vec!["t", "v"]);
        assert!(policy.reject_duplicate_dict_keys);
        assert!(policy.reject_duplicate_set_elements);
        assert!(policy.reject_bool_for_int_or_float);
    }

    #[test]
    fn test_codec_error_display_and_equality() {
        let err = CodecError::new("depth exceeded");
        assert_eq!(err.to_string(), "depth exceeded");
        assert_eq!(err, CodecError::new("depth exceeded"));
    }
}
