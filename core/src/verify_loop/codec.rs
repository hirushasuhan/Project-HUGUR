#![forbid(unsafe_code)]

use std::collections::BTreeMap;

use super::policy::CodecError;
use super::strict_json::{parse_strict_json, StrictJson};
use super::{
    MAX_COLLECTION_LENGTH, MAX_ENCODED_JSON_BYTES, MAX_ITEM_COUNT, MAX_RAW_JSON_DEPTH,
    MAX_RAW_JSON_NODES, MAX_RECURSION_DEPTH,
};

// ============================================================================
// 4. Tagged Value Codec (`PaiValue`, `encode_value`, `decode_value`)
// ============================================================================

#[derive(Debug, Clone)]
pub enum PaiValue {
    Bool(bool),
    Int(i64),
    Float(f64),
    Str(String),
    None,
    Bytes(Vec<u8>),
    List(Vec<PaiValue>),
    Tuple(Vec<PaiValue>),
    Set(Vec<PaiValue>),
    FrozenSet(Vec<PaiValue>),
    Dict(Vec<(PaiValue, PaiValue)>),
}

impl PaiValue {
    pub fn python_type_name(&self) -> &'static str {
        match self {
            PaiValue::Bool(_) => "bool",
            PaiValue::Int(_) => "int",
            PaiValue::Float(_) => "float",
            PaiValue::Str(_) => "str",
            PaiValue::None => "NoneType",
            PaiValue::Bytes(_) => "bytes",
            PaiValue::List(_) => "list",
            PaiValue::Tuple(_) => "tuple",
            PaiValue::Set(_) => "set",
            PaiValue::FrozenSet(_) => "frozenset",
            PaiValue::Dict(_) => "dict",
        }
    }

    pub fn is_hashable(&self) -> bool {
        match self {
            PaiValue::Bool(_)
            | PaiValue::Int(_)
            | PaiValue::Float(_)
            | PaiValue::Str(_)
            | PaiValue::None
            | PaiValue::Bytes(_) => true,
            PaiValue::Tuple(elts) | PaiValue::FrozenSet(elts) => {
                elts.iter().all(PaiValue::is_hashable)
            }
            PaiValue::List(_) | PaiValue::Set(_) | PaiValue::Dict(_) => false,
        }
    }
}

fn int_equals_float(i: i64, f: f64) -> bool {
    if !f.is_finite() || f.fract() != 0.0 {
        return false;
    }
    // Note: i64::MIN as f64 is -9223372036854775808.0 (exact power of 2),
    // while i64::MAX as f64 rounds up to 9223372036854775808.0 (2^63).
    if !(-9223372036854775808.0..9223372036854775808.0).contains(&f) {
        return false;
    }
    (f as i128) == (i as i128)
}

/// Emulates Python's `a == b` key equality for hashable values in `set`, `frozenset`, and `dict`.
/// In Python: `True == 1 == 1.0`, `False == 0 == 0.0 == -0.0`, and tuples/frozensets compare
/// recursively using this equality. Two decoded `float("nan")` instances are distinct objects
/// with `nan != nan`.
pub fn python_key_eq(a: &PaiValue, b: &PaiValue) -> bool {
    match (a, b) {
        (PaiValue::Bool(x), PaiValue::Bool(y)) => x == y,
        (PaiValue::Int(x), PaiValue::Int(y)) => x == y,
        (PaiValue::Float(x), PaiValue::Float(y)) => {
            if x.is_nan() || y.is_nan() {
                false
            } else {
                x == y
            }
        }
        (PaiValue::Bool(b_val), PaiValue::Int(i_val))
        | (PaiValue::Int(i_val), PaiValue::Bool(b_val)) => (*b_val as i64) == *i_val,
        (PaiValue::Bool(b_val), PaiValue::Float(f_val))
        | (PaiValue::Float(f_val), PaiValue::Bool(b_val)) => {
            int_equals_float(*b_val as i64, *f_val)
        }
        (PaiValue::Int(i_val), PaiValue::Float(f_val))
        | (PaiValue::Float(f_val), PaiValue::Int(i_val)) => int_equals_float(*i_val, *f_val),
        (PaiValue::Str(x), PaiValue::Str(y)) => x == y,
        (PaiValue::Bytes(x), PaiValue::Bytes(y)) => x == y,
        (PaiValue::None, PaiValue::None) => true,
        (PaiValue::Tuple(x), PaiValue::Tuple(y)) => {
            x.len() == y.len() && x.iter().zip(y.iter()).all(|(ex, ey)| python_key_eq(ex, ey))
        }
        (PaiValue::FrozenSet(x), PaiValue::FrozenSet(y)) => {
            x.len() == y.len() && x.iter().all(|ex| y.iter().any(|ey| python_key_eq(ex, ey)))
        }
        _ => false,
    }
}

pub fn base64_encode(bytes: &[u8]) -> String {
    const ALPHABET: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(bytes.len().div_ceil(3) * 4);
    let mut offset = 0;
    while offset + 3 <= bytes.len() {
        let b0 = bytes.get(offset).copied().unwrap_or(0);
        let b1 = bytes.get(offset + 1).copied().unwrap_or(0);
        let b2 = bytes.get(offset + 2).copied().unwrap_or(0);
        out.push(ALPHABET[(b0 >> 2) as usize] as char);
        out.push(ALPHABET[(((b0 & 0x03) << 4) | (b1 >> 4)) as usize] as char);
        out.push(ALPHABET[(((b1 & 0x0f) << 2) | (b2 >> 6)) as usize] as char);
        out.push(ALPHABET[(b2 & 0x3f) as usize] as char);
        offset += 3;
    }
    let rem = bytes.get(offset..).unwrap_or(&[]);
    if rem.len() == 1 {
        let b0 = rem.first().copied().unwrap_or(0);
        out.push(ALPHABET[(b0 >> 2) as usize] as char);
        out.push(ALPHABET[((b0 & 0x03) << 4) as usize] as char);
        out.push('=');
        out.push('=');
    } else if rem.len() == 2 {
        let b0 = rem.first().copied().unwrap_or(0);
        let b1 = rem.get(1).copied().unwrap_or(0);
        out.push(ALPHABET[(b0 >> 2) as usize] as char);
        out.push(ALPHABET[(((b0 & 0x03) << 4) | (b1 >> 4)) as usize] as char);
        out.push(ALPHABET[((b1 & 0x0f) << 2) as usize] as char);
        out.push('=');
    }
    out
}

fn b64_val(b: u8) -> Option<u8> {
    match b {
        b'A'..=b'Z' => Some(b - b'A'),
        b'a'..=b'z' => Some(b - b'a' + 26),
        b'0'..=b'9' => Some(b - b'0' + 52),
        b'+' => Some(62),
        b'/' => Some(63),
        _ => None,
    }
}

/// Decodes a Base64 string matching Python's `base64.b64decode(val.encode("ascii"), validate=True)`.
pub fn base64_decode_strict(s: &str) -> Result<Vec<u8>, CodecError> {
    if !s.is_ascii() {
        return Err(CodecError::new(
            "Base64 payload contains non-ASCII characters",
        ));
    }
    let bytes = s.as_bytes();
    if (bytes.len() & 3) != 0 {
        return Err(CodecError::new("Base64 length is not a multiple of 4"));
    }
    if bytes.is_empty() {
        return Ok(Vec::new());
    }
    let num_quads = bytes.len() / 4;
    let mut out = Vec::with_capacity(num_quads * 3);
    for q_idx in 0..num_quads {
        let is_last = q_idx + 1 == num_quads;
        let base = q_idx * 4;
        let c0 = bytes.get(base).copied().unwrap_or(0);
        let c1 = bytes.get(base + 1).copied().unwrap_or(0);
        let c2 = bytes.get(base + 2).copied().unwrap_or(0);
        let c3 = bytes.get(base + 3).copied().unwrap_or(0);

        let v0 = b64_val(c0).ok_or_else(|| CodecError::new("Invalid base64 character"))?;
        let v1 = b64_val(c1).ok_or_else(|| CodecError::new("Invalid base64 character"))?;

        if c2 == b'=' {
            if !is_last || c3 != b'=' {
                return Err(CodecError::new("Invalid base64 padding"));
            }
            out.push((v0 << 2) | (v1 >> 4));
        } else if c3 == b'=' {
            if !is_last {
                return Err(CodecError::new(
                    "Invalid base64 padding in non-final quantum",
                ));
            }
            let v2 = b64_val(c2).ok_or_else(|| CodecError::new("Invalid base64 character"))?;
            out.push((v0 << 2) | (v1 >> 4));
            out.push(((v1 & 0x0f) << 4) | (v2 >> 2));
        } else {
            let v2 = b64_val(c2).ok_or_else(|| CodecError::new("Invalid base64 character"))?;
            let v3 = b64_val(c3).ok_or_else(|| CodecError::new("Invalid base64 character"))?;
            out.push((v0 << 2) | (v1 >> 4));
            out.push(((v1 & 0x0f) << 4) | (v2 >> 2));
            out.push(((v2 & 0x03) << 6) | v3);
        }
    }
    Ok(out)
}

struct ItemCounter {
    count: usize,
    limit: usize,
}

impl ItemCounter {
    fn new(limit: usize) -> Self {
        Self { count: 0, limit }
    }

    fn increment(&mut self) -> Result<(), CodecError> {
        self.count += 1;
        if self.count > self.limit {
            return Err(CodecError::new(format!(
                "Codec item limit exceeded: {} items",
                self.limit
            )));
        }
        Ok(())
    }
}

/// Encodes a `PaiValue` into a `StrictJson` tagged envelope `{"t": tag, "v": payload}`.
pub fn encode_value_strict(val: &PaiValue) -> Result<StrictJson, CodecError> {
    let mut counter = ItemCounter::new(MAX_ITEM_COUNT);
    encode_value_inner(val, 0, &mut counter)
}

/// Encodes a `PaiValue` into a `serde_json::Value` tagged envelope `{"t": tag, "v": payload}`.
pub fn encode_value(val: &PaiValue) -> Result<serde_json::Value, CodecError> {
    let strict = encode_value_strict(val)?;
    strict.to_serde_value()
}

fn make_envelope_obj(tag: &str, v: StrictJson) -> StrictJson {
    let mut map = BTreeMap::new();
    map.insert("t".to_string(), StrictJson::Str(tag.to_string()));
    map.insert("v".to_string(), v);
    StrictJson::Object(map)
}

fn encode_value_inner(
    val: &PaiValue,
    depth: usize,
    counter: &mut ItemCounter,
) -> Result<StrictJson, CodecError> {
    counter.increment()?;
    if depth > MAX_RECURSION_DEPTH {
        return Err(CodecError::new(format!(
            "Codec recursion depth limit exceeded: {}",
            MAX_RECURSION_DEPTH
        )));
    }

    match val {
        PaiValue::Bool(b) => Ok(make_envelope_obj("bool", StrictJson::Bool(*b))),
        PaiValue::Int(i) => Ok(make_envelope_obj("int", StrictJson::Int(*i))),
        PaiValue::Float(f) => {
            if f.is_nan() {
                Ok(make_envelope_obj(
                    "float",
                    StrictJson::Str("nan".to_string()),
                ))
            } else if f.is_infinite() {
                let s = if *f > 0.0 { "inf" } else { "-inf" };
                Ok(make_envelope_obj("float", StrictJson::Str(s.to_string())))
            } else {
                Ok(make_envelope_obj("float", StrictJson::Float(*f)))
            }
        }
        PaiValue::Str(s) => Ok(make_envelope_obj("str", StrictJson::Str(s.clone()))),
        PaiValue::None => Ok(make_envelope_obj("none", StrictJson::Null)),
        PaiValue::Bytes(b) => Ok(make_envelope_obj(
            "bytes",
            StrictJson::Str(base64_encode(b)),
        )),
        PaiValue::List(items) => {
            if items.len() > MAX_COLLECTION_LENGTH {
                return Err(CodecError::new(format!(
                    "Codec item limit exceeded: collection length {} > {}",
                    items.len(),
                    MAX_COLLECTION_LENGTH
                )));
            }
            let mut out = Vec::with_capacity(items.len());
            for x in items {
                out.push(encode_value_inner(x, depth + 1, counter)?);
            }
            Ok(make_envelope_obj("list", StrictJson::Array(out)))
        }
        PaiValue::Tuple(items) => {
            if items.len() > MAX_COLLECTION_LENGTH {
                return Err(CodecError::new(format!(
                    "Codec item limit exceeded: collection length {} > {}",
                    items.len(),
                    MAX_COLLECTION_LENGTH
                )));
            }
            let mut out = Vec::with_capacity(items.len());
            for x in items {
                out.push(encode_value_inner(x, depth + 1, counter)?);
            }
            Ok(make_envelope_obj("tuple", StrictJson::Array(out)))
        }
        PaiValue::Set(items) => {
            if items.len() > MAX_COLLECTION_LENGTH {
                return Err(CodecError::new(format!(
                    "Codec item limit exceeded: collection length {} > {}",
                    items.len(),
                    MAX_COLLECTION_LENGTH
                )));
            }
            let mut out = Vec::with_capacity(items.len());
            for x in items {
                out.push(encode_value_inner(x, depth + 1, counter)?);
            }
            out.sort_by_key(|item| item.to_python_canonical_json());
            Ok(make_envelope_obj("set", StrictJson::Array(out)))
        }
        PaiValue::FrozenSet(items) => {
            if items.len() > MAX_COLLECTION_LENGTH {
                return Err(CodecError::new(format!(
                    "Codec item limit exceeded: collection length {} > {}",
                    items.len(),
                    MAX_COLLECTION_LENGTH
                )));
            }
            let mut out = Vec::with_capacity(items.len());
            for x in items {
                out.push(encode_value_inner(x, depth + 1, counter)?);
            }
            out.sort_by_key(|item| item.to_python_canonical_json());
            Ok(make_envelope_obj("frozenset", StrictJson::Array(out)))
        }
        PaiValue::Dict(pairs) => {
            if pairs.len() > MAX_COLLECTION_LENGTH {
                return Err(CodecError::new(format!(
                    "Codec item limit exceeded: collection length {} > {}",
                    pairs.len(),
                    MAX_COLLECTION_LENGTH
                )));
            }
            let mut out = Vec::with_capacity(pairs.len());
            for (k, v) in pairs {
                let enc_k = encode_value_inner(k, depth + 1, counter)?;
                let enc_v = encode_value_inner(v, depth + 1, counter)?;
                out.push(StrictJson::Array(vec![enc_k, enc_v]));
            }
            Ok(make_envelope_obj("dict", StrictJson::Array(out)))
        }
    }
}

/// Decodes a `serde_json::Value` tagged envelope into a `PaiValue`.
pub fn decode_value(envelope: &serde_json::Value) -> Result<PaiValue, CodecError> {
    let strict = StrictJson::from_serde_value(envelope);
    decode_value_strict(&strict)
}

/// Decodes a `StrictJson` tagged envelope into a `PaiValue`.
pub fn decode_value_strict(envelope: &StrictJson) -> Result<PaiValue, CodecError> {
    let mut counter = ItemCounter::new(MAX_ITEM_COUNT);
    decode_value_inner(envelope, 0, &mut counter)
}

/// Parses a raw JSON string with strict bounds (<= 1 MiB, no duplicate keys, no NaN/Infinity,
/// i64 integer bounds) and decodes the resulting tagged envelope into a `PaiValue`.
pub fn decode_envelope_json(raw_json: &str) -> Result<PaiValue, CodecError> {
    let strict = parse_strict_json(
        raw_json,
        MAX_ENCODED_JSON_BYTES,
        MAX_RAW_JSON_DEPTH,
        MAX_RAW_JSON_NODES,
        None,
        true,
    )
    .map_err(CodecError::new)?;
    decode_value_strict(&strict)
}

fn decode_value_inner(
    envelope: &StrictJson,
    depth: usize,
    counter: &mut ItemCounter,
) -> Result<PaiValue, CodecError> {
    counter.increment()?;
    if depth > MAX_RECURSION_DEPTH {
        return Err(CodecError::new(format!(
            "Codec recursion depth limit exceeded: {}",
            MAX_RECURSION_DEPTH
        )));
    }

    let map = match envelope {
        StrictJson::Object(m) if m.len() == 2 => m,
        _ => {
            return Err(CodecError::new(
                "Malformed envelope: must be a dict containing strictly 't' and 'v' keys",
            ))
        }
    };

    let tag_val = map.get("t").ok_or_else(|| {
        CodecError::new("Malformed envelope: must be a dict containing strictly 't' and 'v' keys")
    })?;
    let val = map.get("v").ok_or_else(|| {
        CodecError::new("Malformed envelope: must be a dict containing strictly 't' and 'v' keys")
    })?;

    let tag = match tag_val {
        StrictJson::Str(s) => s.as_str(),
        _ => return Err(CodecError::new("Unknown or non-string codec tag")),
    };

    match tag {
        "int" => match val {
            StrictJson::Int(i) => Ok(PaiValue::Int(*i)),
            StrictJson::OutOfRangeInt => Err(CodecError::new(
                "Integer out of signed 64-bit range [-9223372036854775808, 9223372036854775807]",
            )),
            _ => Err(CodecError::new("Invalid payload for tag 'int'")),
        },
        "bool" => match val {
            StrictJson::Bool(b) => Ok(PaiValue::Bool(*b)),
            _ => Err(CodecError::new("Invalid payload for tag 'bool'")),
        },
        "float" => match val {
            StrictJson::Str(s) => match s.as_str() {
                "nan" => Ok(PaiValue::Float(f64::NAN)),
                "inf" => Ok(PaiValue::Float(f64::INFINITY)),
                "-inf" => Ok(PaiValue::Float(f64::NEG_INFINITY)),
                _ => Err(CodecError::new(format!(
                    "Invalid float special string: {}",
                    s
                ))),
            },
            StrictJson::Int(i) => Ok(PaiValue::Float(*i as f64)),
            StrictJson::Float(f) => {
                if !f.is_finite() {
                    return Err(CodecError::new(
                        "Non-finite numeric float payload must use canonical string ('nan', 'inf', '-inf')",
                    ));
                }
                Ok(PaiValue::Float(*f))
            }
            _ => Err(CodecError::new("Invalid payload for tag 'float'")),
        },
        "str" => match val {
            StrictJson::Str(s) => Ok(PaiValue::Str(s.clone())),
            _ => Err(CodecError::new("Invalid payload for tag 'str'")),
        },
        "none" => match val {
            StrictJson::Null => Ok(PaiValue::None),
            _ => Err(CodecError::new("Invalid payload for tag 'none'")),
        },
        "bytes" => match val {
            StrictJson::Str(s) => {
                let decoded = base64_decode_strict(s)?;
                Ok(PaiValue::Bytes(decoded))
            }
            _ => Err(CodecError::new("Invalid payload for tag 'bytes'")),
        },
        "list" => {
            let arr = match val {
                StrictJson::Array(a) => a,
                _ => return Err(CodecError::new("Invalid payload for tag 'list'")),
            };
            if arr.len() > MAX_COLLECTION_LENGTH {
                return Err(CodecError::new(format!(
                    "Codec item limit exceeded: list length {} > {}",
                    arr.len(),
                    MAX_COLLECTION_LENGTH
                )));
            }
            let mut out = Vec::with_capacity(arr.len());
            for item in arr {
                out.push(decode_value_inner(item, depth + 1, counter)?);
            }
            Ok(PaiValue::List(out))
        }
        "tuple" => {
            let arr = match val {
                StrictJson::Array(a) => a,
                _ => return Err(CodecError::new("Invalid payload for tag 'tuple'")),
            };
            if arr.len() > MAX_COLLECTION_LENGTH {
                return Err(CodecError::new(format!(
                    "Codec item limit exceeded: tuple length {} > {}",
                    arr.len(),
                    MAX_COLLECTION_LENGTH
                )));
            }
            let mut out = Vec::with_capacity(arr.len());
            for item in arr {
                out.push(decode_value_inner(item, depth + 1, counter)?);
            }
            Ok(PaiValue::Tuple(out))
        }
        "set" => {
            let arr = match val {
                StrictJson::Array(a) => a,
                _ => return Err(CodecError::new("Invalid payload for tag 'set'")),
            };
            if arr.len() > MAX_COLLECTION_LENGTH {
                return Err(CodecError::new(format!(
                    "Codec item limit exceeded: set length {} > {}",
                    arr.len(),
                    MAX_COLLECTION_LENGTH
                )));
            }
            let mut res_set: Vec<PaiValue> = Vec::with_capacity(arr.len());
            for item_env in arr {
                let item = decode_value_inner(item_env, depth + 1, counter)?;
                if !item.is_hashable() {
                    return Err(CodecError::new("Unhashable element in set"));
                }
                if res_set
                    .iter()
                    .any(|existing| python_key_eq(existing, &item))
                {
                    return Err(CodecError::new("Duplicate element in set envelope"));
                }
                res_set.push(item);
            }
            Ok(PaiValue::Set(res_set))
        }
        "frozenset" => {
            let arr = match val {
                StrictJson::Array(a) => a,
                _ => return Err(CodecError::new("Invalid payload for tag 'frozenset'")),
            };
            if arr.len() > MAX_COLLECTION_LENGTH {
                return Err(CodecError::new(format!(
                    "Codec item limit exceeded: frozenset length {} > {}",
                    arr.len(),
                    MAX_COLLECTION_LENGTH
                )));
            }
            let mut res_set: Vec<PaiValue> = Vec::with_capacity(arr.len());
            for item_env in arr {
                let item = decode_value_inner(item_env, depth + 1, counter)?;
                if !item.is_hashable() {
                    return Err(CodecError::new("Unhashable element in frozenset"));
                }
                if res_set
                    .iter()
                    .any(|existing| python_key_eq(existing, &item))
                {
                    return Err(CodecError::new("Duplicate element in frozenset envelope"));
                }
                res_set.push(item);
            }
            Ok(PaiValue::FrozenSet(res_set))
        }
        "dict" => {
            let arr = match val {
                StrictJson::Array(a) => a,
                _ => return Err(CodecError::new("Invalid payload for tag 'dict'")),
            };
            if arr.len() > MAX_COLLECTION_LENGTH {
                return Err(CodecError::new(format!(
                    "Codec item limit exceeded: dict length {} > {}",
                    arr.len(),
                    MAX_COLLECTION_LENGTH
                )));
            }
            let mut res_pairs: Vec<(PaiValue, PaiValue)> = Vec::with_capacity(arr.len());
            for pair_env in arr {
                let pair_arr = match pair_env {
                    StrictJson::Array(p) if p.len() == 2 => p,
                    _ => return Err(CodecError::new("Invalid dict entry pair")),
                };
                let k_env = pair_arr
                    .first()
                    .ok_or_else(|| CodecError::new("Invalid dict entry pair"))?;
                let v_env = pair_arr
                    .get(1)
                    .ok_or_else(|| CodecError::new("Invalid dict entry pair"))?;
                let k = decode_value_inner(k_env, depth + 1, counter)?;
                let v = decode_value_inner(v_env, depth + 1, counter)?;
                if !k.is_hashable() {
                    return Err(CodecError::new("Unhashable key in dict"));
                }
                if res_pairs.iter().any(|(ek, _)| python_key_eq(ek, &k)) {
                    return Err(CodecError::new("Duplicate key in dict envelope"));
                }
                res_pairs.push((k, v));
            }
            Ok(PaiValue::Dict(res_pairs))
        }
        _ => Err(CodecError::new(format!("Unknown codec tag: {}", tag))),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_codec_policy_and_roundtrip() {
        // Reject duplicate set elements including Python numeric equivalence (1, True, 1.0)
        let dup_set =
            decode_envelope_json(r#"{"t":"set","v":[{"t":"int","v":1},{"t":"bool","v":true}]}"#);
        assert!(dup_set.is_err());

        // Reject duplicate JSON object keys in raw envelope
        let dup_json_keys = decode_envelope_json(r#"{"t":"int","t":"int","v":42}"#);
        assert!(dup_json_keys.is_err());

        // Reject float token for int tag
        let float_for_int = decode_envelope_json(r#"{"t":"int","v":42.0}"#);
        assert!(float_for_int.is_err());
    }

    #[test]
    fn test_base64_strict_roundtrip_and_rejections() {
        let data = b"hugur-codec-bytes\x00\xff";
        let encoded = base64_encode(data);
        assert_eq!(base64_decode_strict(&encoded).unwrap(), data);
        // Invalid length / characters / non-canonical trailing bits
        assert!(base64_decode_strict("abc").is_err());
        assert!(base64_decode_strict("ab=c").is_err());
        assert!(base64_decode_strict("@@==").is_err());
    }

    #[test]
    fn test_python_key_eq_numeric_equivalence() {
        assert!(python_key_eq(&PaiValue::Int(1), &PaiValue::Bool(true)));
        assert!(python_key_eq(&PaiValue::Int(1), &PaiValue::Float(1.0)));
        assert!(python_key_eq(&PaiValue::Int(0), &PaiValue::Float(-0.0)));
        assert!(!python_key_eq(
            &PaiValue::Float(f64::NAN),
            &PaiValue::Float(f64::NAN)
        ));
    }

    #[test]
    fn test_codec_recursion_depth_limit() {
        let mut val = PaiValue::Int(1);
        for _ in 0..=MAX_RECURSION_DEPTH {
            val = PaiValue::List(vec![val]);
        }
        assert!(encode_value(&val).is_err());
    }
}
