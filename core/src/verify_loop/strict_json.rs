#![forbid(unsafe_code)]

use std::collections::BTreeMap;

use super::crypto_float::format_python_float;
use super::policy::CodecError;

// ============================================================================
// 3. Strict Bounded RFC 8259 JSON Value & Parser
// ============================================================================

#[derive(Debug, Clone, PartialEq)]
pub enum StrictJson {
    Null,
    Bool(bool),
    Int(i64),
    OutOfRangeInt,
    Float(f64),
    Str(String),
    Array(Vec<StrictJson>),
    Object(BTreeMap<String, StrictJson>),
}

impl StrictJson {
    /// Converts a `serde_json::Value` (with `arbitrary_precision` enabled) into `StrictJson`,
    /// preserving the exact distinction between integer tokens and float tokens, and flagging
    /// integers outside `[i64::MIN, i64::MAX]` as `StrictJson::OutOfRangeInt`.
    pub fn from_serde_value(val: &serde_json::Value) -> Self {
        match val {
            serde_json::Value::Null => StrictJson::Null,
            serde_json::Value::Bool(b) => StrictJson::Bool(*b),
            serde_json::Value::Number(n) => {
                let raw = n.to_string();
                if raw.contains('.') || raw.contains('e') || raw.contains('E') {
                    match raw.parse::<f64>() {
                        Ok(f) => StrictJson::Float(f),
                        Err(_) => StrictJson::Float(f64::INFINITY),
                    }
                } else {
                    match raw.parse::<i64>() {
                        Ok(i) => StrictJson::Int(i),
                        Err(_) => StrictJson::OutOfRangeInt,
                    }
                }
            }
            serde_json::Value::String(s) => StrictJson::Str(s.clone()),
            serde_json::Value::Array(arr) => {
                StrictJson::Array(arr.iter().map(StrictJson::from_serde_value).collect())
            }
            serde_json::Value::Object(map) => {
                let mut out = BTreeMap::new();
                for (k, v) in map {
                    out.insert(k.clone(), StrictJson::from_serde_value(v));
                }
                StrictJson::Object(out)
            }
        }
    }

    pub fn to_serde_value(&self) -> Result<serde_json::Value, CodecError> {
        match self {
            StrictJson::Null => Ok(serde_json::Value::Null),
            StrictJson::Bool(b) => Ok(serde_json::Value::Bool(*b)),
            StrictJson::Int(i) => Ok(serde_json::Value::Number(serde_json::Number::from(*i))),
            StrictJson::OutOfRangeInt => Err(CodecError::new("Out-of-range i64 integer")),
            StrictJson::Float(f) => {
                if !f.is_finite() {
                    return Err(CodecError::new(
                        "Non-finite float cannot be raw JSON number",
                    ));
                }
                let s = format_python_float(*f);
                let num: serde_json::Number = serde_json::from_str(&s).map_err(|_| {
                    CodecError::new("Failed to parse canonical float as JSON number")
                })?;
                Ok(serde_json::Value::Number(num))
            }
            StrictJson::Str(s) => Ok(serde_json::Value::String(s.clone())),
            StrictJson::Array(arr) => {
                let mut out = Vec::with_capacity(arr.len());
                for item in arr {
                    out.push(item.to_serde_value()?);
                }
                Ok(serde_json::Value::Array(out))
            }
            StrictJson::Object(map) => {
                let mut out = serde_json::Map::with_capacity(map.len());
                for (k, v) in map {
                    out.insert(k.clone(), v.to_serde_value()?);
                }
                Ok(serde_json::Value::Object(out))
            }
        }
    }

    /// Formats `StrictJson` identically to Python's `json.dumps(obj, sort_keys=True)`:
    /// - `ensure_ascii=True`
    /// - `item_separator=", "` and `key_separator=": "`
    /// - keys sorted in Unicode code point order (`BTreeMap`)
    pub fn to_python_canonical_json(&self) -> String {
        let mut buf = String::new();
        self.write_python_canonical_json(&mut buf);
        buf
    }

    fn write_python_canonical_json(&self, out: &mut String) {
        match self {
            StrictJson::Null => out.push_str("null"),
            StrictJson::Bool(true) => out.push_str("true"),
            StrictJson::Bool(false) => out.push_str("false"),
            StrictJson::Int(n) => out.push_str(&n.to_string()),
            StrictJson::OutOfRangeInt => out.push_str("null"),
            StrictJson::Float(f) => {
                out.push_str(&format_python_float(*f));
            }
            StrictJson::Str(s) => write_python_json_string(s, out),
            StrictJson::Array(items) => {
                out.push('[');
                for (idx, item) in items.iter().enumerate() {
                    if idx > 0 {
                        out.push_str(", ");
                    }
                    item.write_python_canonical_json(out);
                }
                out.push(']');
            }
            StrictJson::Object(map) => {
                out.push('{');
                for (idx, (k, v)) in map.iter().enumerate() {
                    if idx > 0 {
                        out.push_str(", ");
                    }
                    write_python_json_string(k, out);
                    out.push_str(": ");
                    v.write_python_canonical_json(out);
                }
                out.push('}');
            }
        }
    }
}

fn write_python_json_string(s: &str, out: &mut String) {
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\x08' => out.push_str("\\b"),
            '\x0c' => out.push_str("\\f"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => {
                out.push_str(&format!("\\u{:04x}", c as u32));
            }
            c if (c as u32) <= 0x7e => {
                out.push(c);
            }
            c if (c as u32) <= 0xffff => {
                out.push_str(&format!("\\u{:04x}", c as u32));
            }
            c => {
                let u = (c as u32) - 0x10000;
                let high = 0xd800 | ((u >> 10) & 0x3ff);
                let low = 0xdc00 | (u & 0x3ff);
                out.push_str(&format!("\\u{:04x}\\u{:04x}", high, low));
            }
        }
    }
    out.push('"');
}

struct StrictJsonParser<'a> {
    bytes: &'a [u8],
    raw_str: &'a str,
    pos: usize,
    max_depth: usize,
    max_nodes: usize,
    max_collection_len: Option<usize>,
    allow_floats: bool,
    nodes: usize,
}

impl<'a> StrictJsonParser<'a> {
    fn new(
        raw_str: &'a str,
        max_depth: usize,
        max_nodes: usize,
        max_collection_len: Option<usize>,
        allow_floats: bool,
    ) -> Self {
        Self {
            bytes: raw_str.as_bytes(),
            raw_str,
            pos: 0,
            max_depth,
            max_nodes,
            max_collection_len,
            allow_floats,
            nodes: 0,
        }
    }

    fn bump_node(&mut self) -> Result<(), String> {
        self.nodes += 1;
        if self.nodes > self.max_nodes {
            return Err(format!(
                "JSON node count limit exceeded: {}",
                self.max_nodes
            ));
        }
        Ok(())
    }

    fn skip_ws(&mut self) {
        while let Some(&b) = self.bytes.get(self.pos) {
            if matches!(b, b' ' | b'\t' | b'\n' | b'\r') {
                self.pos += 1;
            } else {
                break;
            }
        }
    }

    fn peek(&self) -> Option<u8> {
        self.bytes.get(self.pos).copied()
    }

    fn parse_root(&mut self) -> Result<StrictJson, String> {
        self.skip_ws();
        let val = self.parse_value(0)?;
        self.skip_ws();
        if self.pos != self.bytes.len() {
            return Err("Trailing characters after JSON value".to_string());
        }
        Ok(val)
    }

    fn parse_value(&mut self, depth: usize) -> Result<StrictJson, String> {
        if depth > self.max_depth {
            return Err(format!(
                "JSON nesting depth limit exceeded: {}",
                self.max_depth
            ));
        }
        self.bump_node()?;
        self.skip_ws();
        let b = self
            .peek()
            .ok_or_else(|| "Unexpected EOF in JSON".to_string())?;
        match b {
            b'{' => self.parse_object(depth),
            b'[' => self.parse_array(depth),
            b'"' => self.parse_string().map(StrictJson::Str),
            b't' => {
                if self.bytes.get(self.pos..self.pos + 4) == Some(b"true") {
                    self.pos += 4;
                    Ok(StrictJson::Bool(true))
                } else {
                    Err("Invalid token starting with 't'".to_string())
                }
            }
            b'f' => {
                if self.bytes.get(self.pos..self.pos + 5) == Some(b"false") {
                    self.pos += 5;
                    Ok(StrictJson::Bool(false))
                } else {
                    Err("Invalid token starting with 'f'".to_string())
                }
            }
            b'n' => {
                if self.bytes.get(self.pos..self.pos + 4) == Some(b"null") {
                    self.pos += 4;
                    Ok(StrictJson::Null)
                } else {
                    Err("Invalid token starting with 'n'".to_string())
                }
            }
            b'-' | b'0'..=b'9' => self.parse_number(),
            _ => Err(format!("Unexpected byte in JSON: 0x{:02x}", b)),
        }
    }

    fn parse_object(&mut self, depth: usize) -> Result<StrictJson, String> {
        self.pos += 1; // consume '{'
        self.skip_ws();
        let mut map = BTreeMap::new();
        if self.peek() == Some(b'}') {
            self.pos += 1;
            return Ok(StrictJson::Object(map));
        }
        loop {
            self.skip_ws();
            if self.peek() != Some(b'"') {
                return Err("Expected string key in JSON object".to_string());
            }
            self.bump_node()?;
            let key = self.parse_string()?;
            if map.contains_key(&key) {
                return Err(format!("Duplicate key in JSON object: {:?}", key));
            }
            self.skip_ws();
            if self.peek() != Some(b':') {
                return Err("Expected ':' after key in JSON object".to_string());
            }
            self.pos += 1;
            let val = self.parse_value(depth + 1)?;
            map.insert(key, val);
            if let Some(limit) = self.max_collection_len {
                if map.len() > limit {
                    return Err(format!("JSON object length exceeds limit {}", limit));
                }
            }
            self.skip_ws();
            match self.peek() {
                Some(b',') => {
                    self.pos += 1;
                }
                Some(b'}') => {
                    self.pos += 1;
                    return Ok(StrictJson::Object(map));
                }
                _ => return Err("Expected ',' or '}' in JSON object".to_string()),
            }
        }
    }

    fn parse_array(&mut self, depth: usize) -> Result<StrictJson, String> {
        self.pos += 1; // consume '['
        self.skip_ws();
        let mut arr = Vec::new();
        if self.peek() == Some(b']') {
            self.pos += 1;
            return Ok(StrictJson::Array(arr));
        }
        loop {
            let val = self.parse_value(depth + 1)?;
            arr.push(val);
            if let Some(limit) = self.max_collection_len {
                if arr.len() > limit {
                    return Err(format!("JSON array length exceeds limit {}", limit));
                }
            }
            self.skip_ws();
            match self.peek() {
                Some(b',') => {
                    self.pos += 1;
                }
                Some(b']') => {
                    self.pos += 1;
                    return Ok(StrictJson::Array(arr));
                }
                _ => return Err("Expected ',' or ']' in JSON array".to_string()),
            }
        }
    }

    fn parse_hex4(&mut self) -> Result<u16, String> {
        let slice = self
            .bytes
            .get(self.pos..self.pos + 4)
            .ok_or_else(|| "Unexpected EOF in \\uXXXX escape".to_string())?;
        let mut val: u16 = 0;
        for &b in slice {
            let digit = match b {
                b'0'..=b'9' => (b - b'0') as u16,
                b'a'..=b'f' => (b - b'a' + 10) as u16,
                b'A'..=b'F' => (b - b'A' + 10) as u16,
                _ => return Err("Invalid hex digit in \\uXXXX escape".to_string()),
            };
            val = (val << 4) | digit;
        }
        self.pos += 4;
        Ok(val)
    }

    fn parse_string(&mut self) -> Result<String, String> {
        self.pos += 1; // consume opening '"'
        let mut out = String::new();
        while self.pos < self.bytes.len() {
            let b = self.bytes.get(self.pos).copied().unwrap_or(0);
            if b == b'"' {
                self.pos += 1;
                return Ok(out);
            }
            if b == b'\\' {
                self.pos += 1;
                let esc = self
                    .bytes
                    .get(self.pos)
                    .copied()
                    .ok_or_else(|| "Unexpected EOF after '\\' in string".to_string())?;
                self.pos += 1;
                match esc {
                    b'"' => out.push('"'),
                    b'\\' => out.push('\\'),
                    b'/' => out.push('/'),
                    b'b' => out.push('\x08'),
                    b'f' => out.push('\x0c'),
                    b'n' => out.push('\n'),
                    b'r' => out.push('\r'),
                    b't' => out.push('\t'),
                    b'u' => {
                        let code = self.parse_hex4()?;
                        if (0xd800..=0xdbff).contains(&code) {
                            // High surrogate: must be followed by \uDC00..=\uDFFF
                            if self.bytes.get(self.pos..self.pos + 2) != Some(b"\\u") {
                                return Err("Lone high surrogate in JSON string".to_string());
                            }
                            self.pos += 2;
                            let low = self.parse_hex4()?;
                            if !(0xdc00..=0xdfff).contains(&low) {
                                return Err("Invalid low surrogate in JSON string".to_string());
                            }
                            let combined = 0x10000
                                + (((code - 0xd800) as u32) << 10)
                                + ((low - 0xdc00) as u32);
                            let ch = char::from_u32(combined)
                                .ok_or_else(|| "Invalid surrogate codepoint".to_string())?;
                            out.push(ch);
                        } else if (0xdc00..=0xdfff).contains(&code) {
                            return Err("Lone low surrogate in JSON string".to_string());
                        } else {
                            let ch = char::from_u32(code as u32)
                                .ok_or_else(|| "Invalid Unicode escape".to_string())?;
                            out.push(ch);
                        }
                    }
                    _ => return Err(format!("Invalid string escape: \\{}", esc as char)),
                }
            } else if b < 0x20 {
                return Err(format!(
                    "Unescaped control character in JSON string: 0x{:02x}",
                    b
                ));
            } else {
                // Advance by one full UTF-8 char from self.raw_str at self.pos
                let tail = self
                    .raw_str
                    .get(self.pos..)
                    .ok_or_else(|| "Invalid UTF-8 boundary in JSON string".to_string())?;
                let ch = tail
                    .chars()
                    .next()
                    .ok_or_else(|| "Unexpected EOF in JSON string".to_string())?;
                out.push(ch);
                self.pos += ch.len_utf8();
            }
        }
        Err("Unterminated JSON string".to_string())
    }

    fn parse_number(&mut self) -> Result<StrictJson, String> {
        let start = self.pos;
        if self.peek() == Some(b'-') {
            self.pos += 1;
        }
        match self.peek() {
            Some(b'0') => {
                self.pos += 1;
                if matches!(self.peek(), Some(b'0'..=b'9')) {
                    return Err("Leading zeros are not permitted in JSON numbers".to_string());
                }
            }
            Some(b'1'..=b'9') => {
                self.pos += 1;
                while matches!(self.peek(), Some(b'0'..=b'9')) {
                    self.pos += 1;
                }
            }
            _ => return Err("Expected digit in JSON number".to_string()),
        }

        let mut is_float = false;
        if self.peek() == Some(b'.') {
            is_float = true;
            self.pos += 1;
            if !matches!(self.peek(), Some(b'0'..=b'9')) {
                return Err("Expected digit after decimal point in JSON number".to_string());
            }
            while matches!(self.peek(), Some(b'0'..=b'9')) {
                self.pos += 1;
            }
        }

        if matches!(self.peek(), Some(b'e' | b'E')) {
            is_float = true;
            self.pos += 1;
            if matches!(self.peek(), Some(b'+' | b'-')) {
                self.pos += 1;
            }
            if !matches!(self.peek(), Some(b'0'..=b'9')) {
                return Err("Expected digit in JSON number exponent".to_string());
            }
            while matches!(self.peek(), Some(b'0'..=b'9')) {
                self.pos += 1;
            }
        }

        let num_str = self
            .raw_str
            .get(start..self.pos)
            .ok_or_else(|| "Invalid number slice".to_string())?;

        if is_float {
            if !self.allow_floats {
                return Err(format!("Float literal not permitted: {}", num_str));
            }
            let fval = num_str
                .parse::<f64>()
                .map_err(|e| format!("Invalid JSON float {}: {}", num_str, e))?;
            if !fval.is_finite() {
                return Err(format!(
                    "JSON float overflowed to non-finite value: {}",
                    num_str
                ));
            }
            Ok(StrictJson::Float(fval))
        } else {
            if num_str.len() > 32 {
                return Err("JSON integer exceeds maximum digit length".to_string());
            }
            let ival = num_str
                .parse::<i64>()
                .map_err(|_| format!("JSON integer out of signed 64-bit range: {}", num_str))?;
            Ok(StrictJson::Int(ival))
        }
    }
}

pub fn parse_strict_json(
    raw_json: &str,
    max_bytes: usize,
    max_depth: usize,
    max_nodes: usize,
    max_collection_len: Option<usize>,
    allow_floats: bool,
) -> Result<StrictJson, String> {
    if raw_json.len() > max_bytes {
        return Err(format!(
            "JSON input exceeds maximum byte size ({} > {})",
            raw_json.len(),
            max_bytes
        ));
    }
    let mut parser = StrictJsonParser::new(
        raw_json,
        max_depth,
        max_nodes,
        max_collection_len,
        allow_floats,
    );
    parser.parse_root()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_strict_json_rejects_duplicate_keys_and_trailing_tokens() {
        assert!(parse_strict_json(r#"{"a":1,"a":2}"#, 1024, 16, 100, None, false).is_err());
        assert!(parse_strict_json(r#"{"a":1} trailing"#, 1024, 16, 100, None, false).is_err());
    }

    #[test]
    fn test_strict_json_enforces_size_depth_and_collection_bounds() {
        // Max bytes
        assert!(parse_strict_json(r#"{"a":1}"#, 4, 16, 100, None, false).is_err());
        // Max depth
        let deep = format!("{}{}", "[".repeat(10), "]".repeat(10));
        assert!(parse_strict_json(&deep, 1024, 5, 100, None, false).is_err());
        // Max collection length
        assert!(parse_strict_json("[1,2,3,4]", 1024, 16, 100, Some(3), false).is_err());
        assert!(parse_strict_json("[1,2,3]", 1024, 16, 100, Some(3), false).is_ok());
    }

    #[test]
    fn test_strict_json_surrogate_pair_and_lone_surrogate() {
        // Valid surrogate pair for U+1F600
        let parsed = parse_strict_json(r#""\ud83d\ude00""#, 1024, 16, 100, None, false).unwrap();
        assert_eq!(parsed, StrictJson::Str("\u{1f600}".to_string()));
        // Lone surrogate rejected
        assert!(parse_strict_json(r#""\ud800""#, 1024, 16, 100, None, false).is_err());
    }
}
