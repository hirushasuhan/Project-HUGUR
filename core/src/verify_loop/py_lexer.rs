#![forbid(unsafe_code)]

use super::examples::{is_ident_continue, is_ident_start};
use super::verdict::is_python_whitespace;

// ============================================================================
// 7. Python Expression Subset Lexer & AST for `extract_example_assertions`
// ============================================================================

#[derive(Debug, Clone, PartialEq)]
pub(super) enum PyTokKind {
    Ident(String),
    Int(u64),
    OutOfRangeInt,
    Float(f64),
    Str(String),
    BytesLit,
    LParen,
    RParen,
    LBracket,
    RBracket,
    LBrace,
    RBrace,
    Comma,
    Colon,
    Assign,
    Plus,
    Minus,
    EqEq,
    Gt,
    Lt,
    GtEq,
    LtEq,
}

#[derive(Debug, Clone)]
pub(super) struct PyTok {
    pub(super) kind: PyTokKind,
    pub(super) start: usize,
    pub(super) end: usize,
}

pub(super) fn is_python_keyword(ident: &str) -> bool {
    matches!(
        ident,
        "False"
            | "None"
            | "True"
            | "and"
            | "as"
            | "assert"
            | "async"
            | "await"
            | "break"
            | "class"
            | "continue"
            | "def"
            | "del"
            | "elif"
            | "else"
            | "except"
            | "finally"
            | "for"
            | "from"
            | "global"
            | "if"
            | "import"
            | "in"
            | "is"
            | "lambda"
            | "nonlocal"
            | "not"
            | "or"
            | "pass"
            | "raise"
            | "return"
            | "try"
            | "while"
            | "with"
            | "yield"
    )
}

pub(super) fn tokenize_py_expr(src: &str) -> Result<Vec<PyTok>, ()> {
    if src.contains('\0') {
        return Err(());
    }
    let bytes = src.as_bytes();
    let mut pos = 0;
    let mut tokens = Vec::new();

    while pos < bytes.len() {
        let rest = src.get(pos..).ok_or(())?;
        let first_ch = rest.chars().next().ok_or(())?;
        if is_python_whitespace(first_ch) {
            pos += first_ch.len_utf8();
            continue;
        }

        let start = pos;
        let b = bytes.get(pos).copied().ok_or(())?;

        // Check string or byte literal with 2-char prefix rb/br (case-insensitive)
        if let (Some(&b1), Some(&b2), Some(&b3)) =
            (bytes.get(pos), bytes.get(pos + 1), bytes.get(pos + 2))
        {
            let is_rb = matches!(
                (b1, b2),
                (b'r' | b'R', b'b' | b'B') | (b'b' | b'B', b'r' | b'R')
            );
            if is_rb && matches!(b3, b'\'' | b'"') {
                pos += 2;
                let _ = consume_py_quoted_string(src, &mut pos, true)?;
                tokens.push(PyTok {
                    kind: PyTokKind::BytesLit,
                    start,
                    end: pos,
                });
                continue;
            }
        }

        // Check string or byte literal with optional prefix b/B/r/R/u/U
        if matches!(b, b'b' | b'B' | b'r' | b'R' | b'u' | b'U') {
            let next_b = bytes.get(pos + 1).copied();
            if matches!(next_b, Some(b'\'' | b'"')) {
                let is_bytes = matches!(b, b'b' | b'B');
                let is_raw = matches!(b, b'r' | b'R');
                pos += 1;
                let content = consume_py_quoted_string(src, &mut pos, is_raw)?;
                let kind = if is_bytes {
                    PyTokKind::BytesLit
                } else {
                    PyTokKind::Str(content)
                };
                tokens.push(PyTok {
                    kind,
                    start,
                    end: pos,
                });
                continue;
            }
        }

        match b {
            b'\'' | b'"' => {
                let content = consume_py_quoted_string(src, &mut pos, false)?;
                tokens.push(PyTok {
                    kind: PyTokKind::Str(content),
                    start,
                    end: pos,
                });
            }
            b'(' => {
                pos += 1;
                tokens.push(PyTok {
                    kind: PyTokKind::LParen,
                    start,
                    end: pos,
                });
            }
            b')' => {
                pos += 1;
                tokens.push(PyTok {
                    kind: PyTokKind::RParen,
                    start,
                    end: pos,
                });
            }
            b'[' => {
                pos += 1;
                tokens.push(PyTok {
                    kind: PyTokKind::LBracket,
                    start,
                    end: pos,
                });
            }
            b']' => {
                pos += 1;
                tokens.push(PyTok {
                    kind: PyTokKind::RBracket,
                    start,
                    end: pos,
                });
            }
            b'{' => {
                pos += 1;
                tokens.push(PyTok {
                    kind: PyTokKind::LBrace,
                    start,
                    end: pos,
                });
            }
            b'}' => {
                pos += 1;
                tokens.push(PyTok {
                    kind: PyTokKind::RBrace,
                    start,
                    end: pos,
                });
            }
            b',' => {
                pos += 1;
                tokens.push(PyTok {
                    kind: PyTokKind::Comma,
                    start,
                    end: pos,
                });
            }
            b':' => {
                if bytes.get(pos + 1) == Some(&b'=') {
                    return Err(());
                }
                pos += 1;
                tokens.push(PyTok {
                    kind: PyTokKind::Colon,
                    start,
                    end: pos,
                });
            }
            b'+' => {
                pos += 1;
                tokens.push(PyTok {
                    kind: PyTokKind::Plus,
                    start,
                    end: pos,
                });
            }
            b'-' => {
                pos += 1;
                tokens.push(PyTok {
                    kind: PyTokKind::Minus,
                    start,
                    end: pos,
                });
            }
            b'=' => {
                if bytes.get(pos + 1) == Some(&b'=') {
                    pos += 2;
                    tokens.push(PyTok {
                        kind: PyTokKind::EqEq,
                        start,
                        end: pos,
                    });
                } else {
                    pos += 1;
                    tokens.push(PyTok {
                        kind: PyTokKind::Assign,
                        start,
                        end: pos,
                    });
                }
            }
            b'>' => {
                if bytes.get(pos + 1) == Some(&b'=') {
                    pos += 2;
                    tokens.push(PyTok {
                        kind: PyTokKind::GtEq,
                        start,
                        end: pos,
                    });
                } else if bytes.get(pos + 1) == Some(&b'>') {
                    return Err(());
                } else {
                    pos += 1;
                    tokens.push(PyTok {
                        kind: PyTokKind::Gt,
                        start,
                        end: pos,
                    });
                }
            }
            b'<' => {
                if bytes.get(pos + 1) == Some(&b'=') {
                    pos += 2;
                    tokens.push(PyTok {
                        kind: PyTokKind::LtEq,
                        start,
                        end: pos,
                    });
                } else if bytes.get(pos + 1) == Some(&b'<') {
                    return Err(());
                } else {
                    pos += 1;
                    tokens.push(PyTok {
                        kind: PyTokKind::Lt,
                        start,
                        end: pos,
                    });
                }
            }
            b'0'..=b'9' | b'.' => {
                let tok_kind = consume_py_number(src, &mut pos)?;
                tokens.push(PyTok {
                    kind: tok_kind,
                    start,
                    end: pos,
                });
            }
            _ if is_ident_start(first_ch) => {
                pos += first_ch.len_utf8();
                while let Some(rem) = src.get(pos..) {
                    if let Some(c) = rem.chars().next() {
                        if is_ident_continue(c) {
                            pos += c.len_utf8();
                        } else {
                            break;
                        }
                    } else {
                        break;
                    }
                }
                let ident = src.get(start..pos).ok_or(())?.to_string();
                tokens.push(PyTok {
                    kind: PyTokKind::Ident(ident),
                    start,
                    end: pos,
                });
            }
            _ => return Err(()),
        }
    }

    Ok(tokens)
}

fn consume_py_quoted_string(src: &str, pos: &mut usize, is_raw: bool) -> Result<String, ()> {
    let bytes = src.as_bytes();
    let q = bytes.get(*pos).copied().ok_or(())?;
    let is_triple = bytes.get(*pos..*pos + 3) == Some(&[q, q, q]);
    if is_triple {
        *pos += 3;
    } else {
        *pos += 1;
    }
    let mut out = String::new();
    while *pos < bytes.len() {
        if is_triple {
            if bytes.get(*pos..*pos + 3) == Some(&[q, q, q]) {
                *pos += 3;
                return Ok(out);
            }
        } else if bytes.get(*pos) == Some(&q) {
            *pos += 1;
            return Ok(out);
        }

        let b = bytes.get(*pos).copied().ok_or(())?;
        if is_raw {
            if b == b'\\' {
                let next_b = bytes.get(*pos + 1).copied();
                if next_b == Some(q) {
                    out.push('\\');
                    out.push(q as char);
                    *pos += 2;
                    continue;
                }
            }
            let tail = src.get(*pos..).ok_or(())?;
            let ch = tail.chars().next().ok_or(())?;
            if ch == '\0' {
                return Err(());
            }
            if !is_triple && (ch == '\n' || ch == '\r') {
                return Err(());
            }
            out.push(ch);
            *pos += ch.len_utf8();
            continue;
        }

        if b == b'\\' {
            *pos += 1;
            let esc_b = bytes.get(*pos).copied().ok_or(())?;
            match esc_b {
                b'\n' => {
                    *pos += 1;
                }
                b'\r' => {
                    *pos += 1;
                    if bytes.get(*pos) == Some(&b'\n') {
                        *pos += 1;
                    }
                }
                b'n' => {
                    *pos += 1;
                    out.push('\n');
                }
                b'r' => {
                    *pos += 1;
                    out.push('\r');
                }
                b't' => {
                    *pos += 1;
                    out.push('\t');
                }
                b'\\' => {
                    *pos += 1;
                    out.push('\\');
                }
                b'\'' => {
                    *pos += 1;
                    out.push('\'');
                }
                b'"' => {
                    *pos += 1;
                    out.push('"');
                }
                b'a' => {
                    *pos += 1;
                    out.push('\x07');
                }
                b'b' => {
                    *pos += 1;
                    out.push('\x08');
                }
                b'f' => {
                    *pos += 1;
                    out.push('\x0c');
                }
                b'v' => {
                    *pos += 1;
                    out.push('\x0b');
                }
                b'0'..=b'7' => {
                    let mut val = 0u32;
                    let mut digits = 0;
                    while digits < 3 {
                        if let Some(&oct_b) = bytes.get(*pos) {
                            if matches!(oct_b, b'0'..=b'7') {
                                val = val * 8 + (oct_b - b'0') as u32;
                                *pos += 1;
                                digits += 1;
                                continue;
                            }
                        }
                        break;
                    }
                    if val == 0 {
                        return Err(());
                    }
                    let ch = char::from_u32(val).ok_or(())?;
                    out.push(ch);
                }
                b'x' => {
                    *pos += 1;
                    let h1 = bytes.get(*pos).copied().ok_or(())?;
                    let h2 = bytes.get(*pos + 1).copied().ok_or(())?;
                    if !h1.is_ascii_hexdigit() || !h2.is_ascii_hexdigit() {
                        return Err(());
                    }
                    *pos += 2;
                    let hex_bytes = [h1, h2];
                    let hex_slice = std::str::from_utf8(&hex_bytes).map_err(|_| ())?;
                    let hex_val = u8::from_str_radix(hex_slice, 16).map_err(|_| ())?;
                    if hex_val == 0 {
                        return Err(());
                    }
                    out.push(hex_val as char);
                }
                b'u' => {
                    *pos += 1;
                    let slice = bytes.get(*pos..*pos + 4).ok_or(())?;
                    if !slice.iter().all(|c| c.is_ascii_hexdigit()) {
                        return Err(());
                    }
                    *pos += 4;
                    let hex_str = std::str::from_utf8(slice).map_err(|_| ())?;
                    let cp = u32::from_str_radix(hex_str, 16).map_err(|_| ())?;
                    if cp == 0 || (0xD800..=0xDFFF).contains(&cp) {
                        return Err(());
                    }
                    let ch = char::from_u32(cp).ok_or(())?;
                    out.push(ch);
                }
                b'U' => {
                    *pos += 1;
                    let slice = bytes.get(*pos..*pos + 8).ok_or(())?;
                    if !slice.iter().all(|c| c.is_ascii_hexdigit()) {
                        return Err(());
                    }
                    *pos += 8;
                    let hex_str = std::str::from_utf8(slice).map_err(|_| ())?;
                    let cp = u32::from_str_radix(hex_str, 16).map_err(|_| ())?;
                    if cp == 0 || cp > 0x10FFFF || (0xD800..=0xDFFF).contains(&cp) {
                        return Err(());
                    }
                    let ch = char::from_u32(cp).ok_or(())?;
                    out.push(ch);
                }
                b'N' => {
                    return Err(());
                }
                _ => {
                    let tail = src.get(*pos..).ok_or(())?;
                    let esc_ch = tail.chars().next().ok_or(())?;
                    *pos += esc_ch.len_utf8();
                    out.push('\\');
                    out.push(esc_ch);
                }
            }
        } else {
            let tail = src.get(*pos..).ok_or(())?;
            let ch = tail.chars().next().ok_or(())?;
            if (ch as u32) < 0x20 {
                if ch == '\t' {
                    // allowed
                } else if is_triple && (ch == '\n' || ch == '\r') {
                    // allowed in triple-quoted string
                } else {
                    return Err(());
                }
            }
            out.push(ch);
            *pos += ch.len_utf8();
        }
    }
    Err(())
}

fn consume_py_number(src: &str, pos: &mut usize) -> Result<PyTokKind, ()> {
    let bytes = src.as_bytes();
    let start = *pos;

    // Check 0x / 0o / 0b integer prefixes
    if bytes.get(*pos) == Some(&b'0') {
        if let Some(&prefix) = bytes.get(*pos + 1) {
            let radix = match prefix {
                b'x' | b'X' => Some(16),
                b'o' | b'O' => Some(8),
                b'b' | b'B' => Some(2),
                _ => None,
            };
            if let Some(r) = radix {
                *pos += 2;
                let dig_start = *pos;
                while let Some(&b) = bytes.get(*pos) {
                    let valid_dig = match r {
                        16 => b.is_ascii_hexdigit() || b == b'_',
                        8 => (b'0'..=b'7').contains(&b) || b == b'_',
                        2 => b == b'0' || b == b'1' || b == b'_',
                        _ => false,
                    };
                    if valid_dig {
                        *pos += 1;
                    } else {
                        break;
                    }
                }
                let raw_digits = src.get(dig_start..*pos).ok_or(())?;
                if raw_digits.is_empty() || raw_digits.ends_with('_') || raw_digits.contains("__") {
                    return Err(());
                }
                let clean: String = raw_digits.chars().filter(|&c| c != '_').collect();
                if clean.is_empty() {
                    return Err(());
                }
                return match u64::from_str_radix(&clean, r) {
                    Ok(v) => Ok(PyTokKind::Int(v)),
                    Err(_) => Ok(PyTokKind::OutOfRangeInt),
                };
            }
        }
    }

    let mut is_float = false;
    if bytes.get(*pos) == Some(&b'.') {
        is_float = true;
        *pos += 1;
        if !matches!(bytes.get(*pos), Some(b'0'..=b'9')) {
            return Err(());
        }
        while matches!(bytes.get(*pos), Some(b'0'..=b'9' | b'_')) {
            *pos += 1;
        }
    } else {
        while matches!(bytes.get(*pos), Some(b'0'..=b'9' | b'_')) {
            *pos += 1;
        }
        if bytes.get(*pos) == Some(&b'.') {
            is_float = true;
            *pos += 1;
            while matches!(bytes.get(*pos), Some(b'0'..=b'9' | b'_')) {
                *pos += 1;
            }
        }
    }

    if matches!(bytes.get(*pos), Some(b'e' | b'E')) {
        is_float = true;
        *pos += 1;
        if matches!(bytes.get(*pos), Some(b'+' | b'-')) {
            *pos += 1;
        }
        if !matches!(bytes.get(*pos), Some(b'0'..=b'9')) {
            return Err(());
        }
        while matches!(bytes.get(*pos), Some(b'0'..=b'9' | b'_')) {
            *pos += 1;
        }
    }

    // Reject trailing identifier characters like `123abc` or `10j`
    if let Some(rem) = src.get(*pos..) {
        if let Some(next_ch) = rem.chars().next() {
            if is_ident_start(next_ch) {
                return Err(());
            }
        }
    }

    let raw_tok = src.get(start..*pos).ok_or(())?;
    if raw_tok.starts_with('_')
        || raw_tok.ends_with('_')
        || raw_tok.contains("__")
        || raw_tok.contains("_.")
        || raw_tok.contains("._")
        || raw_tok.contains("_e")
        || raw_tok.contains("_E")
        || raw_tok.contains("e_")
        || raw_tok.contains("E_")
        || raw_tok.contains("+_")
        || raw_tok.contains("-_")
    {
        return Err(());
    }

    let clean: String = raw_tok.chars().filter(|&c| c != '_').collect();
    if is_float {
        let f = clean.parse::<f64>().map_err(|_| ())?;
        Ok(PyTokKind::Float(f))
    } else {
        // Reject leading zeros on non-zero decimal integer literals (e.g. `01`)
        if clean.starts_with('0') && clean.chars().any(|c| c != '0') {
            return Err(());
        }
        if clean.len() > 32 {
            return Ok(PyTokKind::OutOfRangeInt);
        }
        match clean.parse::<u64>() {
            Ok(v) => Ok(PyTokKind::Int(v)),
            Err(_) => Ok(PyTokKind::OutOfRangeInt),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_python_keyword_recognition() {
        assert!(is_python_keyword("def"));
        assert!(is_python_keyword("None"));
        assert!(is_python_keyword("True"));
        assert!(!is_python_keyword("solve"));
    }

    #[test]
    fn test_tokenize_numbers_strings_and_operators() {
        let toks = tokenize_py_expr("solve(0x10, 1.5, rb'hi') >= -2").unwrap();
        assert_eq!(toks[0].kind, PyTokKind::Ident("solve".to_string()));
        assert_eq!(toks[1].kind, PyTokKind::LParen);
        assert_eq!(toks[2].kind, PyTokKind::Int(16));
        assert_eq!(toks[4].kind, PyTokKind::Float(1.5));
        assert_eq!(toks[6].kind, PyTokKind::BytesLit);
        assert_eq!(toks[8].kind, PyTokKind::GtEq);
        assert_eq!(toks[9].kind, PyTokKind::Minus);
        assert_eq!(toks[10].kind, PyTokKind::Int(2));
    }

    #[test]
    fn test_tokenize_rejects_control_chars_and_bad_escapes() {
        assert!(tokenize_py_expr("'\\x4'").is_err());
        assert!(tokenize_py_expr("'\\0'").is_err());
        assert!(tokenize_py_expr("'\x01'").is_err());
    }
}
