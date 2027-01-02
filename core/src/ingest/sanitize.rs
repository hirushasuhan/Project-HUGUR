#![forbid(unsafe_code)]

use std::borrow::Cow;

use super::limits::{UNTRUSTED_BEGIN_MARKER, UNTRUSTED_END_MARKER};

const BEGIN_KEYWORD: &str = "UNTRUSTED DATA BEGIN";
const END_KEYWORD: &str = "UNTRUSTED DATA END";
const STRIPPED_MARKER: &str = "[STRIPPED_MARKER]";
const STRIPPED_NONCE: &str = "[STRIPPED_NONCE]";
const TRUNCATED_LINE_SUFFIX: &str = " [TRUNCATED_LINE]";

/// Matches Python Unicode `\s` and `str.strip()` whitespace characters (Unicode `White_Space` plus C0 separators `\x1c`..=`\x1f`).
pub(super) fn is_python_space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\x1c'..='\x1f')
}

#[inline]
fn is_c0_control_byte(b: u8) -> bool {
    matches!(b, 0x00..=0x08 | 0x0B | 0x0C | 0x0E..=0x1F | 0x7F)
}

#[inline]
fn is_osc_start(bytes: &[u8], i: usize) -> Option<usize> {
    let is_7bit = bytes.get(i) == Some(&0x1B) && bytes.get(i + 1) == Some(&b']');
    let is_8bit = bytes.get(i) == Some(&0xC2) && bytes.get(i + 1) == Some(&0x9D);
    if is_7bit || is_8bit {
        Some(2)
    } else {
        None
    }
}

/// Skips a single 7-bit (`\x1b]`) or 8-bit (`\u{009d}`) OSC sequence starting at `start`
/// with prefix length `prefix_len`, returning the byte index immediately after the sequence.
#[inline]
fn skip_osc_sequence(bytes: &[u8], start: usize, prefix_len: usize) -> usize {
    let mut i = start + prefix_len;
    while i < bytes.len() {
        let b = bytes[i];
        if b == 0x07 {
            return i + 1;
        }
        if b == 0x1B {
            if bytes.get(i + 1) == Some(&b'\\') {
                return i + 2;
            }
            return i;
        }
        if b == 0xC2 && bytes.get(i + 1) == Some(&0x9C) {
            return i + 2;
        }
        if b == b'\r' || b == b'\n' {
            return i;
        }
        i += 1;
    }
    i
}

/// Skips zero or more contiguous OSC sequences starting at `i`.
#[inline]
fn skip_contiguous_oscs(bytes: &[u8], mut i: usize) -> usize {
    while let Some(prefix_len) = is_osc_start(bytes, i) {
        i = skip_osc_sequence(bytes, i, prefix_len);
    }
    i
}

/// Attempts to match CSI parameter (`0..=?`), intermediate (` ..=/`), and final (`@..=~`) bytes
/// starting at `body_start`, transparently skipping any embedded OSC sequences so that
/// single-pass scanning matches the sequential OSC -> CSI pass order.
#[inline]
fn match_csi_body(bytes: &[u8], body_start: usize) -> Option<usize> {
    let mut j = skip_contiguous_oscs(bytes, body_start);
    while j < bytes.len() && (b'0'..=b'?').contains(&bytes[j]) {
        j = skip_contiguous_oscs(bytes, j + 1);
    }
    while j < bytes.len() && (b' '..=b'/').contains(&bytes[j]) {
        j = skip_contiguous_oscs(bytes, j + 1);
    }
    if j < bytes.len() && (b'@'..=b'~').contains(&bytes[j]) {
        Some(j + 1)
    } else {
        None
    }
}

/// Returns the UTF-8 byte length of a Unicode bidi control character at `bytes[i..]`, if present.
#[inline]
fn bidi_control_len(bytes: &[u8], i: usize) -> Option<usize> {
    match bytes[i] {
        // U+061C (ARABIC LETTER MARK): D8 9C
        0xD8 if bytes.get(i + 1) == Some(&0x9C) => Some(2),
        // U+200E/F (E2 80 8E..=8F), U+202A..=202E (E2 80 AA..=AE), U+2066..=2069 (E2 81 A6..=A9)
        0xE2 => match (bytes.get(i + 1), bytes.get(i + 2)) {
            (Some(&0x80), Some(&0x8E | &0x8F | &(0xAA..=0xAE))) => Some(3),
            (Some(&0x81), Some(&(0xA6..=0xA9))) => Some(3),
            _ => None,
        },
        _ => None,
    }
}

/// Sanitizes text intended for terminal display (model outputs, file paths, diagnostic text).
pub fn sanitize_terminal_output(text: &str) -> String {
    if text.is_empty() {
        return String::new();
    }

    let bytes = text.as_bytes();
    let needs_work = bytes
        .iter()
        .any(|&b| b == b'\r' || is_c0_control_byte(b) || b >= 0x80);
    if !needs_work {
        return text.to_owned();
    }

    let mut out = String::with_capacity(text.len());
    let mut i = 0usize;
    let mut chunk_start = 0usize;
    // Tracks a bare `\x1b` preserved across stripped OSC/CSI sequences so that Pass 3
    // generic ESC (`\x1b[@-~]`) matches identically to the sequential pipeline.
    let mut pending_esc = false;

    while i < bytes.len() {
        let b = bytes[i];

        if b == 0x1B {
            if chunk_start < i {
                out.push_str(&text[chunk_start..i]);
            }
            if bytes.get(i + 1) == Some(&b']') {
                // 7-bit OSC sequence (`\x1b]...`)
                i = skip_osc_sequence(bytes, i, 2);
                chunk_start = i;
                continue;
            }
            // Skip any OSC sequences immediately following this `\x1b` (as Pass 1 would).
            let after_oscs = skip_contiguous_oscs(bytes, i + 1);
            if bytes.get(after_oscs) == Some(&b'[') {
                if let Some(csi_end) = match_csi_body(bytes, after_oscs + 1) {
                    // Valid 7-bit CSI sequence (`\x1b[...`): stripped in Pass 2, preserving `pending_esc`.
                    i = csi_end;
                    chunk_start = i;
                    continue;
                }
                // Malformed 7-bit CSI: Pass 3 generic ESC strips `\x1b[` (and any earlier bare `\x1b` is dropped).
                pending_esc = false;
                i = after_oscs + 1;
                chunk_start = i;
                continue;
            }
            if let Some(&next_b) = bytes.get(after_oscs) {
                if (b'@'..=b'~').contains(&next_b) {
                    // Generic 7-bit ESC (`\x1b[@-~]`): stripped in Pass 3.
                    pending_esc = false;
                    i = after_oscs + 1;
                    chunk_start = i;
                    continue;
                }
            }
            // Bare `\x1b` not starting OSC, CSI, or generic ESC: survives Passes 1-2 for Pass 3.
            pending_esc = true;
            i = after_oscs;
            chunk_start = i;
            continue;
        }

        if b == 0xC2 {
            if let Some(&b2) = bytes.get(i + 1) {
                if b2 == 0x9D {
                    // 8-bit OSC (`\u{009d}...`): stripped in Pass 1, preserving `pending_esc`.
                    if chunk_start < i {
                        out.push_str(&text[chunk_start..i]);
                    }
                    i = skip_osc_sequence(bytes, i, 2);
                    chunk_start = i;
                    continue;
                }
                if b2 == 0x9B {
                    if chunk_start < i {
                        out.push_str(&text[chunk_start..i]);
                    }
                    if let Some(csi_end) = match_csi_body(bytes, i + 2) {
                        // Valid 8-bit CSI (`\u{009b}...`): stripped in Pass 2, preserving `pending_esc`.
                        i = csi_end;
                        chunk_start = i;
                        continue;
                    }
                    // Malformed 8-bit CSI: survives Pass 2 (blocking any pending `\x1b`), stripped as C1.
                    pending_esc = false;
                    i += 2;
                    chunk_start = i;
                    continue;
                }
                if (0x80..=0x9F).contains(&b2) {
                    // Remaining C1 control character (`U+0080..=U+009F`).
                    if chunk_start < i {
                        out.push_str(&text[chunk_start..i]);
                    }
                    pending_esc = false;
                    i += 2;
                    chunk_start = i;
                    continue;
                }
            }
            pending_esc = false;
            i += 1;
            continue;
        }

        if b == 0xD8 || b == 0xE2 {
            if let Some(bidi_len) = bidi_control_len(bytes, i) {
                if chunk_start < i {
                    out.push_str(&text[chunk_start..i]);
                }
                pending_esc = false;
                i += bidi_len;
                chunk_start = i;
                continue;
            }
            pending_esc = false;
            i += 1;
            continue;
        }

        if b == b'\r' {
            if chunk_start < i {
                out.push_str(&text[chunk_start..i]);
            }
            out.push('\n');
            pending_esc = false;
            if bytes.get(i + 1) == Some(&b'\n') {
                i += 2;
            } else {
                i += 1;
            }
            chunk_start = i;
            continue;
        }

        if is_c0_control_byte(b) {
            if chunk_start < i {
                out.push_str(&text[chunk_start..i]);
            }
            pending_esc = false;
            i += 1;
            chunk_start = i;
            continue;
        }

        if pending_esc {
            pending_esc = false;
            if (b'@'..=b'~').contains(&b) {
                // Pending bare `\x1b` followed by `[@-~]` after stripped OSC/CSI: consumed by Pass 3.
                if chunk_start < i {
                    out.push_str(&text[chunk_start..i]);
                }
                i += 1;
                chunk_start = i;
                continue;
            }
        }

        i += 1;
    }

    if chunk_start < bytes.len() {
        out.push_str(&text[chunk_start..]);
    }

    out
}

/// Normalizes UTF-8 text content, strips C0 controls (except `\n` and `\t`), and truncates long lines.
pub fn sanitize_text_content(raw_utf8: &str, max_line_length: usize) -> String {
    let bytes = raw_utf8.as_bytes();
    let mut needs_work = false;
    let mut line_bytes = 0usize;

    for &b in bytes {
        if b == b'\n' {
            line_bytes = 0;
        } else if b == b'\r' || is_c0_control_byte(b) {
            needs_work = true;
            break;
        } else {
            line_bytes += 1;
            if line_bytes > max_line_length {
                needs_work = true;
                break;
            }
        }
    }

    if !needs_work {
        return raw_utf8.to_owned();
    }

    let mut out = String::with_capacity(raw_utf8.len());
    let mut i = 0usize;
    let mut line_chars = 0usize;
    let mut truncated = false;
    let mut chunk_start = 0usize;

    while i < bytes.len() {
        let b = bytes[i];
        if b == b'\n' || b == b'\r' {
            if !truncated && chunk_start < i {
                out.push_str(&raw_utf8[chunk_start..i]);
            }
            out.push('\n');
            if b == b'\r' && bytes.get(i + 1) == Some(&b'\n') {
                i += 2;
            } else {
                i += 1;
            }
            line_chars = 0;
            truncated = false;
            chunk_start = i;
        } else if is_c0_control_byte(b) {
            if !truncated && chunk_start < i {
                out.push_str(&raw_utf8[chunk_start..i]);
            }
            i += 1;
            chunk_start = i;
        } else if (b & 0xC0) != 0x80 {
            // Leading byte of a kept Unicode scalar value (counts exact `char` values).
            if truncated {
                i += 1;
                continue;
            }
            if line_chars == max_line_length {
                if chunk_start < i {
                    out.push_str(&raw_utf8[chunk_start..i]);
                }
                out.push_str(TRUNCATED_LINE_SUFFIX);
                truncated = true;
                i += 1;
                continue;
            }
            line_chars += 1;
            i += 1;
        } else {
            // UTF-8 continuation byte belonging to the current scalar value.
            i += 1;
        }
    }

    if !truncated && chunk_start < bytes.len() {
        out.push_str(&raw_utf8[chunk_start..]);
    }

    out
}

/// Replaces `---\s*UNTRUSTED DATA (BEGIN|END).*?---` occurrences with `[STRIPPED_MARKER]` using UTF-8 slice scanning.
fn replace_untrusted_marker_variations(text: &str) -> Cow<'_, str> {
    let mut pos = 0usize;
    let mut copied_until = 0usize;
    let mut out: Option<String> = None;

    while let Some(rel) = text[pos..].find("---") {
        let start = pos + rel;
        let mut k = start + 3;
        for ch in text[k..].chars() {
            if is_python_space(ch) {
                k += ch.len_utf8();
            } else {
                break;
            }
        }

        let kw_end = if text[k..].starts_with(BEGIN_KEYWORD) {
            Some(k + BEGIN_KEYWORD.len())
        } else if text[k..].starts_with(END_KEYWORD) {
            Some(k + END_KEYWORD.len())
        } else {
            None
        };

        if let Some(m) = kw_end {
            let line_end = text[m..].find('\n').map_or(text.len(), |n| m + n);
            if let Some(close_rel) = text[m..line_end].find("---") {
                let next_pos = m + close_rel + 3;
                let buf = out.get_or_insert_with(|| String::with_capacity(text.len()));
                buf.push_str(&text[copied_until..start]);
                buf.push_str(STRIPPED_MARKER);
                copied_until = next_pos;
                pos = next_pos;
                continue;
            }
        }

        // Advance by 1 byte (`'-'` is ASCII) so overlapping runs like `---- UNTRUSTED...` still match.
        pos = start + 1;
    }

    match out {
        Some(mut buf) => {
            buf.push_str(&text[copied_until..]);
            Cow::Owned(buf)
        }
        None => Cow::Borrowed(text),
    }
}

fn sanitize_header_cow(header: &str) -> Cow<'_, str> {
    let bytes = header.as_bytes();
    let needs_clean = bytes
        .iter()
        .any(|&b| b == b'\r' || b == b'\n' || is_c0_control_byte(b));

    let cleaned: Cow<'_, str> = if !needs_clean {
        Cow::Borrowed(header)
    } else {
        let mut buf = String::with_capacity(header.len());
        let mut i = 0usize;
        let mut chunk_start = 0usize;
        while i < bytes.len() {
            let b = bytes[i];
            if b == b'\r' || b == b'\n' {
                if chunk_start < i {
                    buf.push_str(&header[chunk_start..i]);
                }
                buf.push(' ');
                if b == b'\r' && bytes.get(i + 1) == Some(&b'\n') {
                    i += 2;
                } else {
                    i += 1;
                }
                chunk_start = i;
            } else if is_c0_control_byte(b) {
                if chunk_start < i {
                    buf.push_str(&header[chunk_start..i]);
                }
                i += 1;
                chunk_start = i;
            } else {
                i += 1;
            }
        }
        if chunk_start < bytes.len() {
            buf.push_str(&header[chunk_start..]);
        }
        Cow::Owned(buf)
    };

    let defanged: Cow<'_, str> = if !cleaned.contains("---") {
        cleaned
    } else {
        let mut cur: Cow<'_, str> = match cleaned {
            Cow::Borrowed(s) => replace_untrusted_marker_variations(s),
            Cow::Owned(s) => match replace_untrusted_marker_variations(&s) {
                Cow::Borrowed(_) => Cow::Owned(s),
                Cow::Owned(replaced) => Cow::Owned(replaced),
            },
        };
        if cur.contains(UNTRUSTED_BEGIN_MARKER) {
            cur = Cow::Owned(cur.replace(UNTRUSTED_BEGIN_MARKER, STRIPPED_MARKER));
        }
        if cur.contains(UNTRUSTED_END_MARKER) {
            cur = Cow::Owned(cur.replace(UNTRUSTED_END_MARKER, STRIPPED_MARKER));
        }
        cur
    };

    match defanged {
        Cow::Borrowed(s) => Cow::Borrowed(s.trim_matches(is_python_space)),
        Cow::Owned(s) => {
            let trimmed = s.trim_matches(is_python_space);
            if trimmed.len() == s.len() {
                Cow::Owned(s)
            } else {
                Cow::Owned(trimmed.to_owned())
            }
        }
    }
}

/// Sanitizes header/path string: replaces newlines with spaces, strips C0 controls, and defangs markers.
pub fn sanitize_header(header: &str) -> String {
    sanitize_header_cow(header).into_owned()
}

fn defang_envelope_markers_cow<'a>(text: &'a str, nonce: Option<&str>) -> Cow<'a, str> {
    let mut sanitized: Cow<'a, str> = if !text.contains("---") {
        Cow::Borrowed(text)
    } else {
        let mut cur: Cow<'a, str> = Cow::Borrowed(text);
        if cur.contains(UNTRUSTED_BEGIN_MARKER) {
            cur = Cow::Owned(cur.replace(UNTRUSTED_BEGIN_MARKER, STRIPPED_MARKER));
        }
        if cur.contains(UNTRUSTED_END_MARKER) {
            cur = Cow::Owned(cur.replace(UNTRUSTED_END_MARKER, STRIPPED_MARKER));
        }
        match cur {
            Cow::Borrowed(s) => replace_untrusted_marker_variations(s),
            Cow::Owned(s) => match replace_untrusted_marker_variations(&s) {
                Cow::Borrowed(_) => Cow::Owned(s),
                Cow::Owned(replaced) => Cow::Owned(replaced),
            },
        }
    };

    if let Some(n) = nonce {
        if !n.is_empty() && sanitized.contains(n) {
            let bracketed = format!("[{n}]");
            if sanitized.contains(&bracketed) {
                sanitized = Cow::Owned(sanitized.replace(&bracketed, STRIPPED_NONCE));
            }
            if sanitized.contains(n) {
                sanitized = Cow::Owned(sanitized.replace(n, STRIPPED_NONCE));
            }
        }
    }

    sanitized
}

/// Replaces embedded envelope markers and nonce occurrences to prevent delimiter hijacking.
pub fn defang_envelope_markers(text: &str, nonce: Option<&str>) -> String {
    defang_envelope_markers_cow(text, nonce).into_owned()
}

/// Wraps content inside standardized UNTRUSTED DATA envelope with marker defanging and nonce protection.
pub fn wrap_untrusted_envelope(content: &str, header: Option<&str>, nonce: &str) -> String {
    let clean_body = defang_envelope_markers_cow(content, Some(nonce));
    let clean_header: Option<Cow<'_, str>> = match header {
        Some(h) if !h.is_empty() => Some(match sanitize_header_cow(h) {
            Cow::Borrowed(sh) => defang_envelope_markers_cow(sh, Some(nonce)),
            Cow::Owned(sh) => match defang_envelope_markers_cow(&sh, Some(nonce)) {
                Cow::Borrowed(_) => Cow::Owned(sh),
                Cow::Owned(defanged) => Cow::Owned(defanged),
            },
        }),
        _ => None,
    };

    let begin_prefix = "--- UNTRUSTED DATA BEGIN [";
    let end_prefix = "--- UNTRUSTED DATA END [";
    let marker_suffix = "] ---";
    let header_extra = clean_header
        .as_ref()
        .map_or(0, |h| "Source: ".len() + h.len() + 1);
    let capacity = begin_prefix.len()
        + nonce.len()
        + marker_suffix.len()
        + 1
        + header_extra
        + clean_body.len()
        + 1
        + end_prefix.len()
        + nonce.len()
        + marker_suffix.len();

    let mut out = String::with_capacity(capacity);
    out.push_str(begin_prefix);
    out.push_str(nonce);
    out.push_str(marker_suffix);
    out.push('\n');
    if let Some(ref h) = clean_header {
        out.push_str("Source: ");
        out.push_str(h);
        out.push('\n');
    }
    out.push_str(&clean_body);
    out.push('\n');
    out.push_str(end_prefix);
    out.push_str(nonce);
    out.push_str(marker_suffix);
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_prng::XorShift64;

    fn ref_is_c0_control_char(c: char) -> bool {
        let code = c as u32;
        matches!(code, 0x00..=0x08 | 0x0B | 0x0C | 0x0E..=0x1F | 0x7F)
    }

    fn ref_is_c1_control_char(c: char) -> bool {
        let code = c as u32;
        (0x80..=0x9F).contains(&code)
    }

    fn ref_is_bidi_control_char(c: char) -> bool {
        let code = c as u32;
        matches!(
            code,
            0x061C | 0x200E | 0x200F | 0x202A..=0x202E | 0x2066..=0x2069
        )
    }

    fn ref_strip_osc_sequences(input: &str) -> String {
        let chars: Vec<char> = input.chars().collect();
        let mut out = String::with_capacity(input.len());
        let mut i = 0usize;
        while i < chars.len() {
            let is_7bit_osc = chars[i] == '\x1b' && i + 1 < chars.len() && chars[i + 1] == ']';
            let is_8bit_osc = chars[i] == '\u{009d}';
            if is_7bit_osc || is_8bit_osc {
                i += if is_7bit_osc { 2 } else { 1 };
                while i < chars.len()
                    && !matches!(chars[i], '\x07' | '\x1b' | '\u{009c}' | '\r' | '\n')
                {
                    i += 1;
                }
                if i < chars.len() {
                    if chars[i] == '\x07' || chars[i] == '\u{009c}' {
                        i += 1;
                    } else if chars[i] == '\x1b' && i + 1 < chars.len() && chars[i + 1] == '\\' {
                        i += 2;
                    }
                }
            } else {
                out.push(chars[i]);
                i += 1;
            }
        }
        out
    }

    fn ref_strip_csi_sequences(input: &str) -> String {
        let chars: Vec<char> = input.chars().collect();
        let mut out = String::with_capacity(input.len());
        let mut i = 0usize;
        while i < chars.len() {
            let is_7bit_csi = chars[i] == '\x1b' && i + 1 < chars.len() && chars[i + 1] == '[';
            let is_8bit_csi = chars[i] == '\u{009b}';
            if is_7bit_csi || is_8bit_csi {
                let prefix_len = if is_7bit_csi { 2 } else { 1 };
                let mut j = i + prefix_len;
                while j < chars.len() && ('0'..='?').contains(&chars[j]) {
                    j += 1;
                }
                while j < chars.len() && (' '..='/').contains(&chars[j]) {
                    j += 1;
                }
                if j < chars.len() && ('@'..='~').contains(&chars[j]) {
                    i = j + 1;
                    continue;
                }
            }
            out.push(chars[i]);
            i += 1;
        }
        out
    }

    fn ref_strip_generic_esc_sequences(input: &str) -> String {
        let chars: Vec<char> = input.chars().collect();
        let mut out = String::with_capacity(input.len());
        let mut i = 0usize;
        while i < chars.len() {
            if chars[i] == '\x1b' && i + 1 < chars.len() && ('@'..='~').contains(&chars[i + 1]) {
                i += 2;
            } else {
                out.push(chars[i]);
                i += 1;
            }
        }
        out
    }

    fn ref_sanitize_terminal_output(text: &str) -> String {
        if text.is_empty() {
            return String::new();
        }
        let normalized = text.replace("\r\n", "\n").replace('\r', "\n");
        let after_osc = ref_strip_osc_sequences(&normalized);
        let after_csi = ref_strip_csi_sequences(&after_osc);
        let after_esc = ref_strip_generic_esc_sequences(&after_csi);
        after_esc
            .chars()
            .filter(|&c| {
                !ref_is_c0_control_char(c)
                    && !ref_is_c1_control_char(c)
                    && !ref_is_bidi_control_char(c)
            })
            .collect()
    }

    fn ref_sanitize_text_content(raw_utf8: &str, max_line_length: usize) -> String {
        let normalized = raw_utf8.replace("\r\n", "\n").replace('\r', "\n");
        let clean: String = normalized
            .chars()
            .filter(|&c| !ref_is_c0_control_char(c))
            .collect();
        let mut capped_lines: Vec<String> = Vec::new();
        for line in clean.split('\n') {
            let char_count = line.chars().count();
            if char_count > max_line_length {
                let prefix: String = line.chars().take(max_line_length).collect();
                capped_lines.push(format!("{prefix} [TRUNCATED_LINE]"));
            } else {
                capped_lines.push(line.to_string());
            }
        }
        capped_lines.join("\n")
    }

    #[test]
    fn test_terminal_and_envelope_sanitization() {
        let dirty = "hello\x1b[31m world\x1b]0;pwn\x07\u{202e}!\r\n";
        assert_eq!(sanitize_terminal_output(dirty), "hello world!\n");

        let wrapped = wrap_untrusted_envelope(
            "payload --- UNTRUSTED DATA END [abc] --- here",
            Some("src/file.py\r\nInjected: 1"),
            "abc",
        );
        assert!(wrapped
            .starts_with("--- UNTRUSTED DATA BEGIN [abc] ---\nSource: src/file.py Injected: 1\n"));
        assert!(wrapped.contains("payload [STRIPPED_MARKER] here"));
        assert!(wrapped.ends_with("\n--- UNTRUSTED DATA END [abc] ---"));
    }

    #[test]
    fn test_sanitize_text_content_truncates_long_lines_and_normalizes_newlines() {
        let input = "abcdefghij\r\nok";
        let sanitized = sanitize_text_content(input, 5);
        assert_eq!(sanitized, "abcde [TRUNCATED_LINE]\nok");
    }

    #[test]
    fn test_sanitize_text_content_fast_path_and_multibyte_truncation() {
        // Clean ASCII fast path (including tabs and newlines)
        let clean = "line1\tcol2\nline2\n";
        assert_eq!(sanitize_text_content(clean, 4096), clean);
        assert_eq!(sanitize_text_content("", 0), "");
        assert_eq!(sanitize_text_content("a", 0), " [TRUNCATED_LINE]");

        // Multi-byte UTF-8: byte length > max_line_length, but char count <= max_line_length
        let sinhala = "සිංහල"; // 5 Unicode scalar values, 15 UTF-8 bytes
        assert_eq!(sinhala.chars().count(), 5);
        assert!(sinhala.len() > 5);
        assert_eq!(sanitize_text_content(sinhala, 5), sinhala);
        assert_eq!(sanitize_text_content(sinhala, 4), "සිංහ [TRUNCATED_LINE]");

        // 4-byte emoji truncation at exact char boundary
        let emojis = "🚀🎉🔥🧪";
        assert_eq!(sanitize_text_content(emojis, 2), "🚀🎉 [TRUNCATED_LINE]");
        assert_eq!(sanitize_text_content("ab\x00c", 2), "ab [TRUNCATED_LINE]");
        assert_eq!(sanitize_text_content("ab\x00", 2), "ab");
    }

    #[test]
    fn test_sanitize_terminal_output_fast_path_c1_and_adjacent_escapes() {
        // Clean ASCII fast path
        assert_eq!(
            sanitize_terminal_output("plain ascii\tline1\nline2"),
            "plain ascii\tline1\nline2"
        );

        // 8-bit OSC/CSI and C1 controls
        assert_eq!(
            sanitize_terminal_output("a\u{009d}0;title\u{009c}b\u{009b}31mc\u{0085}d"),
            "abcd"
        );
        // Unterminated 8-bit OSC stops at newline
        assert_eq!(sanitize_terminal_output("a\u{009d}0;title\r\nb"), "a\nb");

        // Adjacent / nested escape sequences where OSC exposes preceding ESC or completes CSI
        let cases = [
            "\x1b\x1b]0;title\x07[31mHello",
            "\x1b\x1b]0;title\x07Ahello",
            "\x1b\u{009d}title\u{009c}[31mHello",
            "\x1b[31\x1b]0;t\x07mHello",
            "\u{009b}31\x1b]0;t\x07mHello",
            "\x1b[31\x1b]0;t\x07\nHello",
            "\x1b\x1b[31mAhello",
            "\x1b\x1b[31m[32mHello",
            "\x1b\x1b\x1b[31mAhello",
            "\x1b\x1b[31m\x00Ahello",
            "\x1b[31\x1b[32mmHello",
            "\x1b]0;t\x1b\x1b[31mHello",
            "\x1b\x1b]0;t\x1b\x1b]0;u\x07[31mHello",
            "\x1b\x1bAB",
            "\x1b\u{009b}bad\nA",
            "\x1b\r\nA",
            "user\u{061c}\u{200e}\u{200f}\u{202a}\u{202e}\u{2066}\u{2069}ok",
        ];
        for case in cases {
            assert_eq!(
                sanitize_terminal_output(case),
                ref_sanitize_terminal_output(case),
                "mismatch for case: {case:?}"
            );
        }
    }

    #[test]
    fn test_marker_variations_unicode_spacing_and_cow_fast_path() {
        // Fast path borrows when "---" is absent or does not form a marker
        assert!(matches!(
            replace_untrusted_marker_variations("clean text without dashes"),
            Cow::Borrowed(_)
        ));
        assert!(matches!(
            replace_untrusted_marker_variations("markdown --- horizontal rule"),
            Cow::Borrowed(_)
        ));

        // Unicode `is_python_space` whitespace (NBSP, EM SPACE, C0 separator \x1f, newline)
        let nbsp_marker = "x ---\u{00a0}\u{2003}\x1fUNTRUSTED DATA BEGIN foo --- y";
        assert_eq!(
            replace_untrusted_marker_variations(nbsp_marker),
            "x [STRIPPED_MARKER] y"
        );
        let multiline_space = "x ---\n  UNTRUSTED DATA END [abc] --- y";
        assert_eq!(
            replace_untrusted_marker_variations(multiline_space),
            "x [STRIPPED_MARKER] y"
        );

        // Overlapping dashes before keyword
        let overlapping = "---- UNTRUSTED DATA BEGIN ---";
        assert_eq!(
            replace_untrusted_marker_variations(overlapping),
            "-[STRIPPED_MARKER]"
        );

        // Exact marker order parity with defang_envelope_markers
        let exact_order = "--- UNTRUSTED DATA BEGIN foo --- UNTRUSTED DATA END ---";
        assert_eq!(
            defang_envelope_markers(exact_order, None),
            "--- UNTRUSTED DATA BEGIN foo [STRIPPED_MARKER]"
        );
    }

    #[test]
    fn test_defang_envelope_markers_with_and_without_nonce() {
        let raw =
            "before --- UNTRUSTED DATA BEGIN [n1] --- middle --- UNTRUSTED DATA END --- after";
        let defanged = defang_envelope_markers(raw, Some("n1"));
        assert!(!defanged.contains("UNTRUSTED DATA BEGIN"));
        assert!(!defanged.contains("UNTRUSTED DATA END"));
        assert!(defanged.contains("[STRIPPED_MARKER]"));

        // Nonce absent fast path
        assert!(matches!(
            defang_envelope_markers_cow("clean payload", Some("n1")),
            Cow::Borrowed("clean payload")
        ));
        // Bracketed and bare nonce replacement
        assert_eq!(
            defang_envelope_markers("a [n1] b n1 c", Some("n1")),
            "a [STRIPPED_NONCE] b [STRIPPED_NONCE] c"
        );
    }

    #[test]
    fn test_differential_fuzz_parity_against_reference_sanitizers() {
        let tokens: &[&str] = &[
            "\x1b",
            "\x1b[",
            "\x1b]",
            "\x1b\\",
            "\u{009b}",
            "\u{009c}",
            "\u{009d}",
            "\u{0085}",
            "\x07",
            "\x00",
            "\x08",
            "\x7f",
            "\t",
            "\r",
            "\n",
            "\r\n",
            "[",
            "]",
            "0",
            "31",
            ";",
            " ",
            "/",
            "m",
            "A",
            "~",
            "@",
            "\u{061c}",
            "\u{200e}",
            "\u{202e}",
            "\u{2066}",
            "සිං",
            "🚀",
            "hello",
        ];

        let mut rng = XorShift64(0xDEAD_BEEF_CAFE_BABE);
        for _ in 0..4000 {
            let count = rng.next_usize(24);
            let mut s = String::new();
            for _ in 0..count {
                s.push_str(tokens[rng.next_usize(tokens.len())]);
            }
            assert_eq!(
                sanitize_terminal_output(&s),
                ref_sanitize_terminal_output(&s),
                "terminal mismatch for: {s:?}"
            );
            let limit = rng.next_usize(12);
            assert_eq!(
                sanitize_text_content(&s, limit),
                ref_sanitize_text_content(&s, limit),
                "text mismatch (limit={limit}) for: {s:?}"
            );
        }
    }
}
