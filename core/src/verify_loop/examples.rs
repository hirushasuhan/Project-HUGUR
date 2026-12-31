#![forbid(unsafe_code)]

use std::collections::BTreeSet;

use super::py_lexer::{is_python_keyword, tokenize_py_expr, PyTok, PyTokKind};
use super::py_parser::{parse_py_eval, PyAstKind, PyAstNode, PyCmpOp, PyParser};
use super::verdict::{is_python_whitespace, python_strip};
use super::{
    MAX_COLLECTION_LENGTH, MAX_EXTRACTED_STATEMENTS, MAX_RECURSION_DEPTH, MAX_VERDICT_STREAM_BYTES,
};

// ============================================================================
// 6. Canonical Example Extraction (`extract_example_assertions`)
// ============================================================================

const FORBIDDEN_EXAMPLE_NAMES: &[&str] = &[
    "open",
    "eval",
    "exec",
    "compile",
    "__import__",
    "system",
    "popen",
    "getattr",
    "setattr",
    "delattr",
    "globals",
    "locals",
    "vars",
    "input",
    "breakpoint",
    "print",
    "int",
    "float",
    "str",
    "bytes",
    "bool",
    "list",
    "tuple",
    "set",
    "dict",
    "frozenset",
    "type",
    "object",
    "super",
    "os",
    "sys",
    "subprocess",
    "shutil",
    "pathlib",
    "socket",
    "urllib",
];

fn is_forbidden_example_name(name: &str) -> bool {
    FORBIDDEN_EXAMPLE_NAMES.contains(&name)
}

pub(super) fn is_ident_start(c: char) -> bool {
    if c.is_ascii_alphabetic() || c == '_' {
        return true;
    }
    let cp = c as u32;
    if (0x0D80..=0x0DFF).contains(&cp) {
        return c.is_alphabetic();
    }
    false
}

pub(super) fn is_ident_continue(c: char) -> bool {
    if c.is_ascii_alphanumeric() || c == '_' {
        return true;
    }
    let cp = c as u32;
    if (0x0D80..=0x0DFF).contains(&cp) {
        return c.is_alphabetic()
            || matches!(
                cp,
                0x0D81..=0x0D83
                    | 0x0DCA
                    | 0x0DCF..=0x0DD6
                    | 0x0DD8..=0x0DDF
                    | 0x0DE6..=0x0DEF
                    | 0x0DF2..=0x0DF3
            );
    }
    if matches!(cp, 0x200C | 0x200D) {
        return true;
    }
    false
}

fn is_valid_identifier(s: &str) -> bool {
    let mut chars = s.chars();
    let Some(first) = chars.next() else {
        return false;
    };
    if !is_ident_start(first) {
        return false;
    }
    chars.all(is_ident_continue)
}

fn python_splitlines(s: &str) -> Vec<&str> {
    let mut lines = Vec::new();
    let mut line_start = 0;
    let mut iter = s.char_indices().peekable();
    while let Some((idx, ch)) = iter.next() {
        let is_break = matches!(
            ch,
            '\n' | '\r'
                | '\x0b'
                | '\x0c'
                | '\x1c'
                | '\x1d'
                | '\x1e'
                | '\u{0085}'
                | '\u{2028}'
                | '\u{2029}'
        );
        if is_break {
            if let Some(seg) = s.get(line_start..idx) {
                lines.push(seg);
            }
            if ch == '\r' {
                if let Some(&(_, '\n')) = iter.peek() {
                    iter.next();
                }
            }
            line_start = iter.peek().map(|&(next_i, _)| next_i).unwrap_or(s.len());
        }
    }
    if line_start < s.len() {
        if let Some(seg) = s.get(line_start..) {
            lines.push(seg);
        }
    }
    lines
}

fn split_code_and_comment(text: &str) -> (String, String) {
    let mut in_quote: Option<char> = None;
    let mut escaped = false;
    for (idx, ch) in text.char_indices() {
        if escaped {
            escaped = false;
            continue;
        }
        if ch == '\\' {
            escaped = true;
            continue;
        }
        if let Some(q) = in_quote {
            if ch == q {
                in_quote = None;
            }
        } else if ch == '\'' || ch == '"' {
            in_quote = Some(ch);
        } else if ch == '#' {
            let left = text.get(..idx).map(python_strip).unwrap_or("");
            let right = text.get(idx + 1..).map(python_strip).unwrap_or("");
            return (left.to_string(), right.to_string());
        }
    }
    (python_strip(text).to_string(), String::new())
}

fn infer_entry_point(prompt: &str, section: &str) -> Option<String> {
    let marker = if prompt.contains("Example:") {
        "Example:"
    } else {
        "Examples:"
    };
    let header = prompt.split_once(marker).map(|(h, _)| h).unwrap_or(prompt);

    // Pattern 1: \bdef\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*\(
    for m in find_keyword_ident_matches(header, "def", true) {
        if !m.starts_with('_') && !is_forbidden_example_name(&m) {
            return Some(m);
        }
    }
    // Pattern 2: `([a-zA-Z_][a-zA-Z0-9_]*)\s*\(
    for m in find_backtick_call_matches(header) {
        if !m.starts_with('_') && !is_forbidden_example_name(&m) {
            return Some(m);
        }
    }
    // Pattern 3: \bfunction\s+`?([a-zA-Z_][a-zA-Z0-9_]*)\b
    for m in find_keyword_ident_matches(header, "function", false) {
        if !m.starts_with('_') && !is_forbidden_example_name(&m) {
            return Some(m);
        }
    }
    // Fallback in section: ^\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\(
    for line in section.split('\n') {
        let trimmed = python_strip(line);
        let mut chars = trimmed.char_indices();
        let Some((_, first)) = chars.next() else {
            continue;
        };
        if !is_ident_start(first) {
            continue;
        }
        let mut end_idx = first.len_utf8();
        for (i, c) in chars {
            if is_ident_continue(c) {
                end_idx = i + c.len_utf8();
            } else {
                break;
            }
        }
        let Some(ident) = trimmed.get(..end_idx) else {
            continue;
        };
        let rest = trimmed.get(end_idx..).map(python_strip).unwrap_or("");
        if rest.starts_with('(') && !ident.starts_with('_') && !is_forbidden_example_name(ident) {
            return Some(ident.to_string());
        }
    }

    None
}

fn find_keyword_ident_matches(text: &str, kw: &str, require_open_paren: bool) -> Vec<String> {
    let mut results = Vec::new();
    let chars: Vec<(usize, char)> = text.char_indices().collect();
    let mut i = 0;
    while i < chars.len() {
        let (byte_pos, ch) = chars[i];
        let prev_is_word = if i > 0 {
            is_ident_continue(chars[i - 1].1)
        } else {
            false
        };
        if !prev_is_word && text.get(byte_pos..).is_some_and(|s| s.starts_with(kw)) {
            let after_kw_byte = byte_pos + kw.len();
            let after_slice = text.get(after_kw_byte..).unwrap_or("");
            let mut after_chars = after_slice.char_indices().peekable();
            if let Some(&(_, first_after)) = after_chars.peek() {
                if is_python_whitespace(first_after) {
                    while let Some(&(_, c)) = after_chars.peek() {
                        if is_python_whitespace(c) {
                            after_chars.next();
                        } else {
                            break;
                        }
                    }
                    if !require_open_paren {
                        if let Some(&(_, '`')) = after_chars.peek() {
                            after_chars.next();
                        }
                    }
                    if let Some(&(id_start_rel, id_first)) = after_chars.peek() {
                        if is_ident_start(id_first) {
                            let id_start = after_kw_byte + id_start_rel;
                            let mut id_end = id_start + id_first.len_utf8();
                            after_chars.next();
                            while let Some(&(rel_i, c)) = after_chars.peek() {
                                if is_ident_continue(c) {
                                    id_end = after_kw_byte + rel_i + c.len_utf8();
                                    after_chars.next();
                                } else {
                                    break;
                                }
                            }
                            if let Some(ident) = text.get(id_start..id_end) {
                                if require_open_paren {
                                    while let Some(&(_, c)) = after_chars.peek() {
                                        if is_python_whitespace(c) {
                                            after_chars.next();
                                        } else {
                                            break;
                                        }
                                    }
                                    if matches!(after_chars.peek(), Some(&(_, '('))) {
                                        results.push(ident.to_string());
                                    }
                                } else {
                                    results.push(ident.to_string());
                                }
                            }
                        }
                    }
                }
            }
        }
        let _ = ch;
        i += 1;
    }
    results
}

fn find_backtick_call_matches(text: &str) -> Vec<String> {
    let mut results = Vec::new();
    for (byte_pos, ch) in text.char_indices() {
        if ch == '`' {
            let after_bt = text.get(byte_pos + 1..).unwrap_or("");
            let mut chars = after_bt.char_indices().peekable();
            if let Some(&(_, first)) = chars.peek() {
                if is_ident_start(first) {
                    let mut id_end = first.len_utf8();
                    chars.next();
                    while let Some(&(rel_i, c)) = chars.peek() {
                        if is_ident_continue(c) {
                            id_end = rel_i + c.len_utf8();
                            chars.next();
                        } else {
                            break;
                        }
                    }
                    if let Some(ident) = after_bt.get(..id_end) {
                        while let Some(&(_, c)) = chars.peek() {
                            if is_python_whitespace(c) {
                                chars.next();
                            } else {
                                break;
                            }
                        }
                        if matches!(chars.peek(), Some(&(_, '('))) {
                            results.push(ident.to_string());
                        }
                    }
                }
            }
        }
    }
    results
}

fn has_approx_marker(comment: &str) -> bool {
    if comment.contains('~') {
        return true;
    }
    let mut current_word = String::new();
    for ch in comment.chars() {
        if ch.is_alphanumeric() || ch == '_' {
            current_word.push(ch.to_ascii_lowercase());
        } else {
            if matches!(
                current_word.as_str(),
                "approx" | "approximately" | "roughly" | "about" | "estimate" | "rounded"
            ) {
                return true;
            }
            current_word.clear();
        }
    }
    matches!(
        current_word.as_str(),
        "approx" | "approximately" | "roughly" | "about" | "estimate" | "rounded"
    )
}

fn is_exact_2dp_float(val: f64) -> bool {
    if !val.is_finite() {
        return false;
    }
    match format!("{:.2}", val).parse::<f64>() {
        Ok(rounded) => rounded == val,
        Err(_) => false,
    }
}

fn is_safe_literal_ast(
    node: &PyAstNode,
    allowed_vars: Option<&BTreeSet<String>>,
    allow_inexact_floats: bool,
    depth: usize,
) -> bool {
    if depth > MAX_RECURSION_DEPTH {
        return false;
    }
    match &node.kind {
        PyAstKind::Bool | PyAstKind::None | PyAstKind::Bytes => true,
        PyAstKind::Str(s) => !s.contains('\0'),
        PyAstKind::Int(v) => *v <= (i64::MAX as u64),
        PyAstKind::OutOfRangeInt => false,
        PyAstKind::Float(f) => {
            if !f.is_finite() {
                return false;
            }
            if !allow_inexact_floats && !is_exact_2dp_float(*f) {
                return false;
            }
            true
        }
        PyAstKind::Unary { is_neg, operand } => match &operand.kind {
            PyAstKind::Int(v) => {
                if *is_neg {
                    *v <= (i64::MAX as u64) + 1
                } else {
                    *v <= (i64::MAX as u64)
                }
            }
            PyAstKind::OutOfRangeInt => false,
            PyAstKind::Float(f) => {
                if !f.is_finite() {
                    return false;
                }
                if !allow_inexact_floats && !is_exact_2dp_float(*f) {
                    return false;
                }
                true
            }
            _ => false,
        },
        PyAstKind::Call {
            func,
            args,
            keywords,
        } => {
            if func == "float" && args.len() == 1 && keywords.is_empty() {
                if let Some(PyAstNode {
                    kind: PyAstKind::Str(s),
                    ..
                }) = args.first()
                {
                    return matches!(s.as_str(), "inf" | "-inf" | "+inf");
                }
            }
            false
        }
        PyAstKind::List(elts) | PyAstKind::Tuple(elts) | PyAstKind::Set(elts) => {
            if elts.len() > MAX_COLLECTION_LENGTH {
                return false;
            }
            elts.iter()
                .all(|e| is_safe_literal_ast(e, allowed_vars, allow_inexact_floats, depth + 1))
        }
        PyAstKind::Dict(pairs) => {
            if pairs.len() > MAX_COLLECTION_LENGTH {
                return false;
            }
            pairs.iter().all(|(k, v)| {
                is_safe_literal_ast(k, allowed_vars, allow_inexact_floats, depth + 1)
                    && is_safe_literal_ast(v, allowed_vars, allow_inexact_floats, depth + 1)
            })
        }
        PyAstKind::Name(name) => allowed_vars.is_some_and(|vars| vars.contains(name)),
        PyAstKind::Compare { .. } => false,
    }
}

fn is_numeric_literal_ast(node: &PyAstNode, allowed_vars: Option<&BTreeSet<String>>) -> bool {
    match &node.kind {
        PyAstKind::Int(v) => *v <= (i64::MAX as u64),
        PyAstKind::Float(f) => f.is_finite(),
        PyAstKind::Unary { is_neg, operand } => match &operand.kind {
            PyAstKind::Int(v) => {
                if *is_neg {
                    *v <= (i64::MAX as u64) + 1
                } else {
                    *v <= (i64::MAX as u64)
                }
            }
            PyAstKind::Float(f) => f.is_finite(),
            _ => false,
        },
        PyAstKind::Name(name) => allowed_vars.is_some_and(|vars| vars.contains(name)),
        _ => false,
    }
}

fn is_safe_entry_call_ast(
    node: &PyAstNode,
    entry_point: &str,
    allowed_vars: &BTreeSet<String>,
) -> bool {
    if entry_point.is_empty()
        || entry_point.starts_with('_')
        || is_forbidden_example_name(entry_point)
    {
        return false;
    }
    match &node.kind {
        PyAstKind::Call {
            func,
            args,
            keywords,
        } if func == entry_point => {
            if args.len() > MAX_COLLECTION_LENGTH || keywords.len() > MAX_COLLECTION_LENGTH {
                return false;
            }
            args.iter()
                .all(|a| is_safe_literal_ast(a, Some(allowed_vars), true, 0))
                && keywords
                    .iter()
                    .all(|(_, v)| is_safe_literal_ast(v, Some(allowed_vars), true, 0))
        }
        _ => false,
    }
}

fn is_scalar_float_ast(node: &PyAstNode) -> bool {
    match &node.kind {
        PyAstKind::Float(_) => true,
        PyAstKind::Unary { operand, .. } => matches!(operand.kind, PyAstKind::Float(_)),
        _ => false,
    }
}

fn strip_outer_parens(mut s: &str) -> &str {
    loop {
        let trimmed = s.trim();
        if !trimmed.starts_with('(') || !trimmed.ends_with(')') {
            return trimmed;
        }
        let bytes = trimmed.as_bytes();
        let mut depth = 0;
        let mut closes_at_end = false;
        let mut in_single_quote = false;
        let mut in_double_quote = false;
        let mut escaped = false;
        let mut has_top_level_comma = false;
        for (i, &b) in bytes.iter().enumerate() {
            if escaped {
                escaped = false;
                continue;
            }
            if b == b'\\' && (in_single_quote || in_double_quote) {
                escaped = true;
                continue;
            }
            if in_single_quote {
                if b == b'\'' {
                    in_single_quote = false;
                }
                continue;
            }
            if in_double_quote {
                if b == b'"' {
                    in_double_quote = false;
                }
                continue;
            }
            match b {
                b'\'' => in_single_quote = true,
                b'"' => in_double_quote = true,
                b'(' => depth += 1,
                b')' => {
                    depth -= 1;
                    if depth == 0 {
                        if i == bytes.len() - 1 {
                            closes_at_end = true;
                        }
                        break;
                    }
                }
                b',' if depth == 1 => {
                    has_top_level_comma = true;
                }
                _ => {}
            }
        }
        if closes_at_end && !has_top_level_comma {
            if let Some(inner) = trimmed.get(1..trimmed.len() - 1) {
                s = inner;
            } else {
                return trimmed;
            }
        } else {
            return trimmed;
        }
    }
}

/// Deterministically extracts canonical example statements and assertions from a task prompt's
/// `Example:` or `Examples:` docstring section (ADR-011 H1).
pub fn extract_example_assertions(prompt: &str, entry_point: Option<&str>) -> Vec<String> {
    if prompt.is_empty() || prompt.len() > MAX_VERDICT_STREAM_BYTES {
        return Vec::new();
    }
    if !prompt.contains("Example:") && !prompt.contains("Examples:") {
        return Vec::new();
    }

    let marker = if prompt.contains("Example:") {
        "Example:"
    } else {
        "Examples:"
    };
    let Some((_, section)) = prompt.split_once(marker) else {
        return Vec::new();
    };

    let ep_owned: Option<String> = match entry_point {
        Some(s) if !s.is_empty() => Some(s.to_string()),
        _ => infer_entry_point(prompt, section),
    };
    let Some(ep) = ep_owned else {
        return Vec::new();
    };
    if ep.is_empty()
        || ep.starts_with('_')
        || is_forbidden_example_name(&ep)
        || !is_valid_identifier(&ep)
    {
        return Vec::new();
    }

    let lines = python_splitlines(section);
    let mut example_lines: Vec<&str> = Vec::new();
    for line in lines {
        let stripped = python_strip(line);
        if stripped.is_empty() {
            continue;
        }
        if !line.starts_with(' ')
            && !line.starts_with('\t')
            && !example_lines.is_empty()
            && stripped.contains(':')
        {
            break;
        }
        example_lines.push(stripped);
    }

    let mut blocks: Vec<String> = Vec::new();
    let mut current_block: Vec<&str> = Vec::new();
    for line in example_lines {
        if !current_block.is_empty() {
            let joined = current_block.join(" ");
            let (code_part, _) = split_code_and_comment(&joined);
            let open_parens = (code_part.matches('(').count() as isize)
                - (code_part.matches(')').count() as isize);
            let open_brackets = (code_part.matches('[').count() as isize)
                - (code_part.matches(']').count() as isize);
            let open_braces = (code_part.matches('{').count() as isize)
                - (code_part.matches('}').count() as isize);
            if open_parens <= 0 && open_brackets <= 0 && open_braces <= 0 {
                blocks.push(joined);
                current_block.clear();
                current_block.push(line);
                continue;
            }
        }
        current_block.push(line);
    }
    if !current_block.is_empty() {
        blocks.push(current_block.join(" "));
    }

    let mut statements: Vec<String> = Vec::new();
    let mut allowed_vars: BTreeSet<String> = BTreeSet::new();

    for blk in &blocks {
        if statements.len() >= MAX_EXTRACTED_STATEMENTS {
            break;
        }

        let (mut clean_blk, comment_part) = split_code_and_comment(blk);
        if clean_blk.is_empty() {
            continue;
        }
        if !comment_part.is_empty() && has_approx_marker(&comment_part) {
            continue;
        }
        let mut trimmed = clean_blk.trim_end();
        while let Some(stripped) = trimmed.strip_suffix(',') {
            trimmed = stripped.trim_end();
        }
        clean_blk = trimmed.to_string();
        if clean_blk.is_empty() {
            continue;
        }
        if clean_blk.contains('\0') || clean_blk.contains(r"\N{") {
            continue;
        }
        if clean_blk
            .chars()
            .any(|c| (c as u32) < 0x20 && c != '\t' && c != '\n' && c != '\r')
        {
            continue;
        }

        // Pattern 1: Arrow assertion `expr -> expected`
        if let Some((raw_expr, raw_expected)) = clean_blk.split_once("->") {
            let expr = python_strip(raw_expr);
            let expected = python_strip(raw_expected);
            if let (Ok(expr_ast), Ok(expected_ast)) = (parse_py_eval(expr), parse_py_eval(expected))
            {
                if is_safe_entry_call_ast(&expr_ast, &ep, &allowed_vars)
                    && is_safe_literal_ast(&expected_ast, None, false, 0)
                {
                    if is_scalar_float_ast(&expected_ast) {
                        statements.push(format!(
                            "assert isinstance(({}), (int, float)) and not isinstance(({}), bool) and abs(({}) - ({})) <= 1e-3",
                            expr, expr, expr, expected
                        ));
                    } else {
                        statements.push(format!("assert {} == {}", expr, expected));
                    }
                    continue;
                }
            }
            continue;
        }

        // Pattern 2: Direct comparison assertion
        if [">", "<", ">=", "<=", "=="]
            .iter()
            .any(|op| clean_blk.contains(op))
            && clean_blk.contains(&ep)
        {
            if let Ok(PyAstNode {
                kind: PyAstKind::Compare { left, op, right },
                ..
            }) = parse_py_eval(&clean_blk)
            {
                let has_entry_call = is_safe_entry_call_ast(&left, &ep, &allowed_vars)
                    || is_safe_entry_call_ast(&right, &ep, &allowed_vars);
                if has_entry_call {
                    match op {
                        PyCmpOp::Gt | PyCmpOp::Lt | PyCmpOp::GtE | PyCmpOp::LtE => {
                            let left_is_call = is_safe_entry_call_ast(&left, &ep, &allowed_vars);
                            let right_is_call = is_safe_entry_call_ast(&right, &ep, &allowed_vars);
                            let left_ok =
                                left_is_call || is_numeric_literal_ast(&left, Some(&allowed_vars));
                            let right_ok = right_is_call
                                || is_numeric_literal_ast(&right, Some(&allowed_vars));
                            if left_ok && right_ok {
                                if let (Some(lhs), Some(rhs)) = (
                                    clean_blk.get(left.start..left.end),
                                    clean_blk.get(right.start..right.end),
                                ) {
                                    let clean_lhs = strip_outer_parens(lhs);
                                    let clean_rhs = strip_outer_parens(rhs);
                                    if !clean_lhs.is_empty() && !clean_rhs.is_empty() {
                                        statements.push(format!(
                                            "assert isinstance(({}), (int, float)) and not isinstance(({}), bool) and isinstance(({}), (int, float)) and not isinstance(({}), bool) and ({})",
                                            clean_lhs, clean_lhs, clean_rhs, clean_rhs, clean_blk
                                        ));
                                        continue;
                                    }
                                }
                            }
                        }
                        PyCmpOp::Eq => {
                            let left_ok = is_safe_entry_call_ast(&left, &ep, &allowed_vars)
                                || is_safe_literal_ast(&left, Some(&allowed_vars), false, 0);
                            let right_ok = is_safe_entry_call_ast(&right, &ep, &allowed_vars)
                                || is_safe_literal_ast(&right, Some(&allowed_vars), false, 0);
                            if left_ok && right_ok {
                                statements.push(format!("assert {}", clean_blk));
                                continue;
                            }
                        }
                    }
                }
            }
        }

        // Pattern 3: Variable assignment `var = <safe_literal_or_container>`
        if clean_blk.contains('=') && !clean_blk.starts_with("assert") {
            if let Ok(tokens) = tokenize_py_expr(&clean_blk) {
                if tokens.len() >= 3 {
                    if let (
                        Some(PyTok {
                            kind: PyTokKind::Ident(var_name),
                            ..
                        }),
                        Some(PyTok {
                            kind: PyTokKind::Assign,
                            ..
                        }),
                    ) = (tokens.first(), tokens.get(1))
                    {
                        if !is_python_keyword(var_name)
                            && !var_name.starts_with('_')
                            && var_name != &ep
                            && !is_forbidden_example_name(var_name)
                        {
                            if let Some(rhs_tokens) = tokens.get(2..) {
                                let mut rhs_parser = PyParser::new(rhs_tokens);
                                if let Ok(rhs_ast) = rhs_parser.parse_eval_expr() {
                                    if is_safe_literal_ast(&rhs_ast, Some(&allowed_vars), false, 0)
                                    {
                                        allowed_vars.insert(var_name.clone());
                                        statements.push(clean_blk);
                                        continue;
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    if !statements.iter().any(|s| s.starts_with("assert ")) {
        return Vec::new();
    }
    statements
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_paren_neg_assertion_parity() {
        let prompt = "Example:\n  solve(1) > -(1)";
        let stmts = extract_example_assertions(prompt, Some("solve"));
        assert_eq!(stmts.len(), 1);
        assert_eq!(
            stmts[0],
            "assert isinstance((solve(1)), (int, float)) and not isinstance((solve(1)), bool) and isinstance((-(1)), (int, float)) and not isinstance((-(1)), bool) and (solve(1) > -(1))"
        );
    }

    #[test]
    fn test_trailing_comma_assertion_parity() {
        let prompt = "Example:\n  solve(1) -> 1,\n  solve(2) -> 2 ,";
        let stmts = extract_example_assertions(prompt, Some("solve"));
        assert_eq!(stmts.len(), 2);
        assert_eq!(stmts[0], "assert solve(1) == 1");
        assert_eq!(stmts[1], "assert solve(2) == 2");
    }

    #[test]
    fn test_rb_bytes_literal() {
        let prompt = "Example:\n  solve(rb'x') -> 1";
        let stmts = extract_example_assertions(prompt, Some("solve"));
        assert_eq!(stmts.len(), 1);
        assert_eq!(stmts[0], "assert solve(rb'x') == 1");
    }

    #[test]
    fn test_sinhala_entry_point() {
        let prompt = "def සිංහල(n):\nExample:\n  සිංහල(1) -> 2";
        let stmts = extract_example_assertions(prompt, None);
        assert_eq!(stmts.len(), 1);
        assert_eq!(stmts[0], "assert සිංහල(1) == 2");
    }

    #[test]
    fn test_max_extracted_statements_cap() {
        let mut prompt = String::from("Example:\n");
        for i in 0..70 {
            prompt.push_str(&format!("  solve({}) -> {}\n", i, i));
        }
        let stmts = extract_example_assertions(&prompt, Some("solve"));
        assert_eq!(stmts.len(), MAX_EXTRACTED_STATEMENTS);
    }

    #[test]
    fn test_greater_than_paren_rhs() {
        let prompt = "Example:\n  solve(1) > (1)";
        let stmts = extract_example_assertions(prompt, Some("solve"));
        assert_eq!(stmts.len(), 1);
        assert_eq!(
            stmts[0],
            "assert isinstance((solve(1)), (int, float)) and not isinstance((solve(1)), bool) and isinstance((1), (int, float)) and not isinstance((1), bool) and (solve(1) > (1))"
        );
    }

    #[test]
    fn test_rejected_string_escapes_and_nul() {
        let p1 = "Example:\n  solve('\\x4') -> 1";
        assert!(extract_example_assertions(p1, Some("solve")).is_empty());

        let p2 = "Example:\n  solve('\\U00110000') -> 1";
        assert!(extract_example_assertions(p2, Some("solve")).is_empty());

        let p3 = "Example:\n  solve('\\N{SPACE}') -> 1";
        assert!(extract_example_assertions(p3, Some("solve")).is_empty());

        let p4 = "Example:\n  solve('\\0') -> 1";
        assert!(extract_example_assertions(p4, Some("solve")).is_empty());
        let p5 = "Example:\n  solve('\\x00') -> 1";
        assert!(extract_example_assertions(p5, Some("solve")).is_empty());

        let p6 = "Example:\n  solve('\x01') -> 1";
        assert!(extract_example_assertions(p6, Some("solve")).is_empty());
    }

    #[test]
    fn test_rejected_fullwidth_and_compat_identifiers() {
        let p1 = "def \u{ff4f}pen(n):\nExample:\n  \u{ff4f}pen(1) -> 2";
        assert!(extract_example_assertions(p1, None).is_empty());

        let p2 = "def \u{ff45}val(n):\nExample:\n  \u{ff45}val(1) -> 2";
        assert!(extract_example_assertions(p2, None).is_empty());

        let p3 = "def solve\u{00b2}(n):\nExample:\n  solve\u{00b2}(1) -> 2";
        assert!(extract_example_assertions(p3, None).is_empty());
    }
}
