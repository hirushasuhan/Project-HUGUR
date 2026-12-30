#![forbid(unsafe_code)]

// ============================================================================
// 2. Pure-Rust SHA-256, HMAC-SHA256 & Constant-Time Digest Comparison
// ============================================================================

pub use crate::sha256::{hex_encode, sha256, Sha256Hasher};

/// Computes the RFC 2104 HMAC-SHA256 authentication tag over `message` using `key`.
pub fn hmac_sha256(key: &[u8], message: &[u8]) -> [u8; 32] {
    let mut key_block = [0u8; 64];
    if key.len() > 64 {
        let hashed = sha256(key);
        key_block[..32].copy_from_slice(&hashed);
    } else if let Some(slot) = key_block.get_mut(..key.len()) {
        slot.copy_from_slice(key);
    }

    let mut o_key_pad = [0u8; 64];
    let mut i_key_pad = [0u8; 64];
    for i in 0..64 {
        o_key_pad[i] = key_block[i] ^ 0x5c;
        i_key_pad[i] = key_block[i] ^ 0x36;
    }

    let mut inner_input = Vec::with_capacity(64 + message.len());
    inner_input.extend_from_slice(&i_key_pad);
    inner_input.extend_from_slice(message);
    let inner_hash = sha256(&inner_input);

    let mut outer_input = [0u8; 96];
    outer_input[..64].copy_from_slice(&o_key_pad);
    outer_input[64..96].copy_from_slice(&inner_hash);
    sha256(&outer_input)
}

/// Compares two byte slices in constant time (when lengths match) to prevent timing side-channels.
#[inline(never)]
pub fn constant_time_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff: u8 = 0;
    for (&x, &y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    std::hint::black_box(diff) == 0
}

/// Formats a float identically to Python's `repr(float)` and `json.dumps(float)`:
/// - Shortest round-trip digits (via Dragonbox/Ryu scientific form)
/// - Scientific exponent form (`e+XX` / `e-XX` with >=2 exponent digits) when exponent < -4 or >= 16
/// - Positional form with at least one digit after the point (`.0`) when -4 <= exponent < 16
pub fn format_python_float(f: f64) -> String {
    if !f.is_finite() {
        if f.is_nan() {
            return "nan".to_string();
        } else if f > 0.0 {
            return "inf".to_string();
        } else {
            return "-inf".to_string();
        }
    }
    let is_negative = f.is_sign_negative();
    let abs_f = f.abs();
    if abs_f == 0.0 {
        return if is_negative {
            "-0.0".to_string()
        } else {
            "0.0".to_string()
        };
    }

    let s = format!("{:e}", abs_f);
    let Some((mantissa, raw_exp)) = s.split_once('e') else {
        return s;
    };
    let exp: i32 = raw_exp.parse().unwrap_or(0);

    let mut out = String::new();
    if is_negative {
        out.push('-');
    }

    if !(-4..16).contains(&exp) {
        out.push_str(mantissa);
        if exp >= 0 {
            out.push_str(&format!("e+{:02}", exp));
        } else {
            out.push_str(&format!("e-{:02}", -exp));
        }
    } else if exp >= 0 {
        let digits: Vec<char> = mantissa.chars().filter(|c| *c != '.').collect();
        let num_before = (exp + 1) as usize;
        if digits.len() <= num_before {
            for c in &digits {
                out.push(*c);
            }
            for _ in 0..(num_before - digits.len()) {
                out.push('0');
            }
            out.push_str(".0");
        } else {
            for c in &digits[..num_before] {
                out.push(*c);
            }
            out.push('.');
            for c in &digits[num_before..] {
                out.push(*c);
            }
        }
    } else {
        out.push_str("0.");
        let leading_zeros = (-exp - 1) as usize;
        for _ in 0..leading_zeros {
            out.push('0');
        }
        for c in mantissa.chars().filter(|c| *c != '.') {
            out.push(c);
        }
    }

    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_sha256_and_hmac_sha256_vectors() {
        let empty_digest = hex_encode(&sha256(b""));
        assert_eq!(
            empty_digest,
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );

        let abc_digest = hex_encode(&sha256(b"abc"));
        assert_eq!(
            abc_digest,
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );

        // RFC 4231 Test Case 2 for HMAC-SHA256
        let mac = hex_encode(&hmac_sha256(b"Jefe", b"what do ya want for nothing?"));
        assert_eq!(
            mac,
            "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"
        );
        assert!(constant_time_eq(mac.as_bytes(), mac.as_bytes()));
        assert!(!constant_time_eq(mac.as_bytes(), b"different"));

        // RFC 4231 Test Case 6 (key longer than 64-byte block size)
        let long_key = vec![0xaa_u8; 131];
        let mac_long = hex_encode(&hmac_sha256(
            &long_key,
            b"Test Using Larger Than Block-Size Key - Hash Key First",
        ));
        assert_eq!(
            mac_long,
            "60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54"
        );
    }

    #[test]
    fn test_streaming_sha256_hasher_matches_oneshot() {
        let payloads: &[&[u8]] = &[
            b"",
            b"a",
            b"abc",
            b"message digest",
            b"abcdefghijklmnopqrstuvwxyz",
            &[42u8; 55],
            &[42u8; 56],
            &[42u8; 64],
            &[42u8; 65],
            &[42u8; 119],
            &[42u8; 120],
            &[42u8; 128],
            &[42u8; 1000],
        ];

        for payload in payloads {
            let oneshot = sha256(payload);
            for chunk_size in [1, 2, 7, 16, 55, 64, 100] {
                let mut hasher = Sha256Hasher::new();
                for chunk in payload.chunks(chunk_size) {
                    hasher.update(chunk);
                }
                let streamed = hasher.finalize();
                assert_eq!(
                    streamed,
                    oneshot,
                    "Streaming SHA-256 with chunk size {} differed from oneshot for payload len {}",
                    chunk_size,
                    payload.len()
                );
            }
        }
    }

    #[test]
    fn test_format_python_float_parity() {
        let cases: &[(f64, &str)] = &[
            (0.0, "0.0"),
            (-0.0, "-0.0"),
            (1.0, "1.0"),
            (-1.0, "-1.0"),
            (1.5, "1.5"),
            (-1.5, "-1.5"),
            (1e-4, "0.0001"),
            (-1e-4, "-0.0001"),
            (1e-5, "1e-05"),
            (-1e-5, "-1e-05"),
            (1.25e-5, "1.25e-05"),
            (-1.25e-5, "-1.25e-05"),
            (1e15, "1000000000000000.0"),
            (-1e15, "-1000000000000000.0"),
            (1e16, "1e+16"),
            (-1e16, "-1e+16"),
            (1.25e16, "1.25e+16"),
            (-1.25e16, "-1.25e+16"),
            (1e22, "1e+22"),
            (-1e22, "-1e+22"),
            (5e-324, "5e-324"),
            (-5e-324, "-5e-324"),
            (1.7976931348623157e+308, "1.7976931348623157e+308"),
            (2.2250738585072014e-308, "2.2250738585072014e-308"),
        ];
        for &(v, expected) in cases {
            let got = format_python_float(v);
            assert_eq!(got, expected, "Mismatch for {}", v);
        }
    }
}
