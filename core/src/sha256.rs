//! Pure-Rust FIPS 180-4 SHA-256 and hexadecimal encoding/decoding.
//!
//! Zero external dependencies so this module can be shared between the
//! `pai-core` library and `core/build.rs` via `#[path = "src/sha256.rs"]`.

#![forbid(unsafe_code)]

const SHA256_K: [u32; 64] = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

fn sha256_compress(state: &mut [u32; 8], block: &[u8; 64]) {
    let mut w = [0u32; 64];
    for (i, slot) in w.iter_mut().take(16).enumerate() {
        let base = i * 4;
        if let (Some(&b0), Some(&b1), Some(&b2), Some(&b3)) = (
            block.get(base),
            block.get(base + 1),
            block.get(base + 2),
            block.get(base + 3),
        ) {
            *slot = u32::from_be_bytes([b0, b1, b2, b3]);
        }
    }
    for i in 16..64 {
        let w_i_15 = w.get(i - 15).copied().unwrap_or(0);
        let w_i_2 = w.get(i - 2).copied().unwrap_or(0);
        let w_i_16 = w.get(i - 16).copied().unwrap_or(0);
        let w_i_7 = w.get(i - 7).copied().unwrap_or(0);
        let s0 = w_i_15.rotate_right(7) ^ w_i_15.rotate_right(18) ^ (w_i_15 >> 3);
        let s1 = w_i_2.rotate_right(17) ^ w_i_2.rotate_right(19) ^ (w_i_2 >> 10);
        if let Some(slot) = w.get_mut(i) {
            *slot = w_i_16.wrapping_add(s0).wrapping_add(w_i_7).wrapping_add(s1);
        }
    }

    let mut a = state[0];
    let mut b = state[1];
    let mut c = state[2];
    let mut d = state[3];
    let mut e = state[4];
    let mut f = state[5];
    let mut g = state[6];
    let mut h = state[7];

    for i in 0..64 {
        let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
        let ch = (e & f) ^ ((!e) & g);
        let ki = SHA256_K.get(i).copied().unwrap_or(0);
        let wi = w.get(i).copied().unwrap_or(0);
        let temp1 = h
            .wrapping_add(s1)
            .wrapping_add(ch)
            .wrapping_add(ki)
            .wrapping_add(wi);
        let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
        let maj = (a & b) ^ (a & c) ^ (b & c);
        let temp2 = s0.wrapping_add(maj);

        h = g;
        g = f;
        f = e;
        e = d.wrapping_add(temp1);
        d = c;
        c = b;
        b = a;
        a = temp1.wrapping_add(temp2);
    }

    state[0] = state[0].wrapping_add(a);
    state[1] = state[1].wrapping_add(b);
    state[2] = state[2].wrapping_add(c);
    state[3] = state[3].wrapping_add(d);
    state[4] = state[4].wrapping_add(e);
    state[5] = state[5].wrapping_add(f);
    state[6] = state[6].wrapping_add(g);
    state[7] = state[7].wrapping_add(h);
}

/// Streaming FIPS 180-4 SHA-256 hasher for chunked hashing.
#[derive(Clone, Debug)]
pub struct Sha256Hasher {
    state: [u32; 8],
    count: u64,
    buffer: [u8; 64],
}

impl Sha256Hasher {
    pub fn new() -> Self {
        Self {
            state: [
                0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
                0x5be0cd19,
            ],
            count: 0,
            buffer: [0u8; 64],
        }
    }

    pub fn update(&mut self, data: &[u8]) {
        let mut idx = (self.count as usize) & 0x3f;
        self.count = self.count.wrapping_add(data.len() as u64);
        let mut pos = 0;
        if idx > 0 && idx + data.len() >= 64 {
            let needed = 64 - idx;
            self.buffer[idx..64].copy_from_slice(&data[..needed]);
            sha256_compress(&mut self.state, &self.buffer);
            pos += needed;
            idx = 0;
        }
        while pos + 64 <= data.len() {
            let chunk: &[u8; 64] = data[pos..pos + 64].try_into().unwrap();
            sha256_compress(&mut self.state, chunk);
            pos += 64;
        }
        if pos < data.len() {
            let rem = &data[pos..];
            self.buffer[idx..idx + rem.len()].copy_from_slice(rem);
        }
    }

    pub fn finalize(mut self) -> [u8; 32] {
        let total_bits = self.count.wrapping_mul(8);
        let idx = (self.count as usize) & 0x3f;
        self.buffer[idx] = 0x80;
        if idx < 56 {
            for b in &mut self.buffer[idx + 1..56] {
                *b = 0;
            }
        } else {
            for b in &mut self.buffer[idx + 1..64] {
                *b = 0;
            }
            sha256_compress(&mut self.state, &self.buffer);
            self.buffer = [0u8; 64];
        }
        self.buffer[56..64].copy_from_slice(&total_bits.to_be_bytes());
        sha256_compress(&mut self.state, &self.buffer);
        let mut out = [0u8; 32];
        for (i, val) in self.state.iter().enumerate() {
            out[i * 4..(i + 1) * 4].copy_from_slice(&val.to_be_bytes());
        }
        out
    }
}

impl Default for Sha256Hasher {
    fn default() -> Self {
        Self::new()
    }
}

/// Computes the FIPS 180-4 SHA-256 digest of `data`.
pub fn sha256(data: &[u8]) -> [u8; 32] {
    let mut h = Sha256Hasher::new();
    h.update(data);
    h.finalize()
}

/// Encodes a byte slice as lowercase hexadecimal.
pub fn hex_encode(bytes: &[u8]) -> String {
    const HEX_CHARS: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(bytes.len() * 2);
    for &b in bytes {
        out.push(HEX_CHARS[(b >> 4) as usize] as char);
        out.push(HEX_CHARS[(b & 0x0f) as usize] as char);
    }
    out
}

fn hex_nibble(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

/// Decodes an ASCII hexadecimal string of exact length `N * 2` into a fixed-size byte array.
pub fn decode_hex_array<const N: usize>(s: &str) -> Option<[u8; N]> {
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

/// Decodes an even-length ASCII hexadecimal string into a byte vector.
pub fn decode_hex_bytes(s: &str) -> Option<Vec<u8>> {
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_fips_180_4_standard_vectors() {
        assert_eq!(
            hex_encode(&sha256(b"")),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
        assert_eq!(
            hex_encode(&sha256(b"abc")),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        // 56-byte (448-bit) FIPS 180-4 multi-block padding boundary vector
        assert_eq!(
            hex_encode(&sha256(
                b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq"
            )),
            "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"
        );
    }

    #[test]
    fn test_sha256_padding_boundaries_56_to_63_mod_64() {
        // Covers len % 64 in 56..=63 (plus adjacent 55 and 64) across 1-block and 2-block sizes
        // to guard against two-block padding overflows.
        let vectors: &[(usize, &str)] = &[
            (
                55,
                "9f4390f8d30c2dd92ec9f095b65e2b9ae9b0a925a5258e241c9f1e910f734318",
            ),
            (
                56,
                "b35439a4ac6f0948b6d6f9e3c6af0f5f590ce20f1bde7090ef7970686ec6738a",
            ),
            (
                57,
                "f13b2d724659eb3bf47f2dd6af1accc87b81f09f59f2b75e5c0bed6589dfe8c6",
            ),
            (
                58,
                "d5c039b748aa64665782974ec3dc3025c042edf54dcdc2b5de31385b094cb678",
            ),
            (
                59,
                "111bb261277afd65f0744b247cd3e47d386d71563d0ed995517807d5ebd4fba3",
            ),
            (
                60,
                "11ee391211c6256460b6ed375957fadd8061cafbb31daf967db875aebd5aaad4",
            ),
            (
                61,
                "35d5fc17cfbbadd00f5e710ada39f194c5ad7c766ad67072245f1fad45f0f530",
            ),
            (
                62,
                "f506898cc7c2e092f9eb9fadae7ba50383f5b46a2a4fe5597dbb553a78981268",
            ),
            (
                63,
                "7d3e74a05d7db15bce4ad9ec0658ea98e3f06eeecf16b4c6fff2da457ddc2f34",
            ),
            (
                64,
                "ffe054fe7ae0cb6dc65c3af9b61d5209f439851db43d0ba5997337df154668eb",
            ),
            (
                119,
                "31eba51c313a5c08226adf18d4a359cfdfd8d2e816b13f4af952f7ea6584dcfb",
            ),
            (
                120,
                "2f3d335432c70b580af0e8e1b3674a7c020d683aa5f73aaaedfdc55af904c21c",
            ),
            (
                121,
                "e9615320128cc7a3d6078e9af05603188e5ccbf0d07d8b735d3df5e8e0c1281f",
            ),
            (
                122,
                "cf6c368c04c239cc1688a5a3b39f94a55ce5b7631e027fc0138f0548189c62fa",
            ),
            (
                123,
                "6675ba780648c8506cb002c86621f9d33f8093e12541c690a8d3261c47c92bcc",
            ),
            (
                124,
                "9c1ed60a6337af7d1659339ef95dccb7c91a55b9eaab349341a7f97198eee519",
            ),
            (
                125,
                "a8e1a0f35c15c01a458bcb345528b751556c14850f6f9bdcc9933b8003d29b43",
            ),
            (
                126,
                "36bcf9292589fe6ea3e82fefe3aab1b8ca8b8347ea5a14b23e470ecb3ad7c57b",
            ),
            (
                127,
                "c57e9278af78fa3cab38667bef4ce29d783787a2f731d4e12200270f0c32320a",
            ),
            (
                128,
                "6836cf13bac400e9105071cd6af47084dfacad4e5e302c94bfed24e013afb73e",
            ),
        ];

        for &(len, expected_hex) in vectors {
            let payload = vec![b'a'; len];
            let oneshot = hex_encode(&sha256(&payload));
            assert_eq!(
                oneshot, expected_hex,
                "oneshot SHA-256 mismatch for len={len}"
            );

            for chunk_size in [1, 7, 16, 55, 56, 63, 64] {
                let mut hasher = Sha256Hasher::default();
                for chunk in payload.chunks(chunk_size) {
                    hasher.update(chunk);
                }
                assert_eq!(
                    hex_encode(&hasher.finalize()),
                    expected_hex,
                    "streaming SHA-256 mismatch for len={len}, chunk_size={chunk_size}"
                );
            }
        }
    }

    #[test]
    fn test_hex_encode_lowercase() {
        assert_eq!(hex_encode(&[]), "");
        assert_eq!(
            hex_encode(&[0x00, 0x0a, 0x1b, 0x2c, 0x3d, 0x4e, 0x5f, 0xff]),
            "000a1b2c3d4e5fff"
        );
    }

    #[test]
    fn test_decode_hex_upper_lower_and_mixed_case() {
        let expected = [0x00, 0x0a, 0x1b, 0x2c, 0x3d, 0x4e, 0x5f, 0xff];
        assert_eq!(decode_hex_array::<8>("000a1b2c3d4e5fff"), Some(expected));
        assert_eq!(decode_hex_array::<8>("000A1B2C3D4E5FFF"), Some(expected));
        assert_eq!(decode_hex_array::<8>("000a1B2c3D4e5FfF"), Some(expected));

        assert_eq!(
            decode_hex_bytes("000a1b2c3d4e5fff"),
            Some(expected.to_vec())
        );
        assert_eq!(
            decode_hex_bytes("000A1B2C3D4E5FFF"),
            Some(expected.to_vec())
        );
        assert_eq!(
            decode_hex_bytes("000a1B2c3D4e5FfF"),
            Some(expected.to_vec())
        );
    }

    #[test]
    fn test_decode_hex_empty_strings() {
        assert_eq!(decode_hex_bytes(""), Some(Vec::new()));
        assert_eq!(decode_hex_array::<0>(""), Some([]));
        assert_eq!(decode_hex_array::<1>(""), None);
    }

    #[test]
    fn test_decode_hex_odd_and_wrong_lengths() {
        assert_eq!(decode_hex_bytes("a"), None);
        assert_eq!(decode_hex_bytes("abc"), None);
        assert_eq!(decode_hex_array::<1>("a"), None);
        assert_eq!(decode_hex_array::<1>("abc"), None);
        assert_eq!(decode_hex_array::<2>("0a"), None);
        assert_eq!(decode_hex_array::<2>("0a0b0c"), None);
    }

    #[test]
    fn test_decode_hex_rejects_non_hex_ascii() {
        for bad in [
            "0g", "g0", "0G", "G0", "/0", ":0", "@0", "`0", "zz", "0 ", " 0", "0\n",
        ] {
            assert_eq!(
                decode_hex_bytes(bad),
                None,
                "decode_hex_bytes should reject {bad:?}"
            );
            assert_eq!(
                decode_hex_array::<1>(bad),
                None,
                "decode_hex_array should reject {bad:?}"
            );
        }
    }

    #[test]
    fn test_decode_hex_rejects_multibyte_utf8_without_panicking() {
        // Even-byte-length strings with multi-byte UTF-8 characters (including misaligned
        // byte-index-2 boundaries like "aéa" = [0x61, 0xc3, 0xa9, 0x61]) must return None.
        for bad in ["aéa", "éé", "🎉", "€a", "a€", "a🎉a"] {
            assert_eq!(
                decode_hex_bytes(bad),
                None,
                "decode_hex_bytes should reject UTF-8 {bad:?}"
            );
            assert_eq!(
                decode_hex_array::<2>(bad),
                None,
                "decode_hex_array::<2> should reject UTF-8 {bad:?}"
            );
            assert_eq!(
                decode_hex_array::<3>(bad),
                None,
                "decode_hex_array::<3> should reject UTF-8 {bad:?}"
            );
        }
    }
}
