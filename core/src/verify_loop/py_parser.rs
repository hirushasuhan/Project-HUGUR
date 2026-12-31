#![forbid(unsafe_code)]

use super::py_lexer::{is_python_keyword, tokenize_py_expr, PyTok, PyTokKind};
use super::{MAX_COLLECTION_LENGTH, MAX_RECURSION_DEPTH};

#[derive(Debug, Clone)]
pub(super) enum PyAstKind {
    Bool,
    None,
    Int(u64),
    OutOfRangeInt,
    Float(f64),
    Str(String),
    Bytes,
    Name(String),
    Unary {
        is_neg: bool,
        operand: Box<PyAstNode>,
    },
    List(Vec<PyAstNode>),
    Tuple(Vec<PyAstNode>),
    Set(Vec<PyAstNode>),
    Dict(Vec<(PyAstNode, PyAstNode)>),
    Call {
        func: String,
        args: Vec<PyAstNode>,
        keywords: Vec<(String, PyAstNode)>,
    },
    Compare {
        left: Box<PyAstNode>,
        op: PyCmpOp,
        right: Box<PyAstNode>,
    },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum PyCmpOp {
    Eq,
    Gt,
    Lt,
    GtE,
    LtE,
}

#[derive(Debug, Clone)]
pub(super) struct PyAstNode {
    pub(super) kind: PyAstKind,
    pub(super) start: usize,
    pub(super) end: usize,
}

pub(super) struct PyParser<'a> {
    tokens: &'a [PyTok],
    pos: usize,
}

impl<'a> PyParser<'a> {
    pub(super) fn new(tokens: &'a [PyTok]) -> Self {
        Self { tokens, pos: 0 }
    }

    fn peek(&self) -> Option<&'a PyTok> {
        self.tokens.get(self.pos)
    }

    fn next_tok(&mut self) -> Option<&'a PyTok> {
        let tok = self.tokens.get(self.pos)?;
        self.pos += 1;
        Some(tok)
    }

    pub(super) fn parse_eval_expr(&mut self) -> Result<PyAstNode, ()> {
        let node = self.parse_tuple_or_compare(0)?;
        if self.pos != self.tokens.len() {
            return Err(());
        }
        Ok(node)
    }

    fn parse_tuple_or_compare(&mut self, depth: usize) -> Result<PyAstNode, ()> {
        if depth > MAX_RECURSION_DEPTH + 4 {
            return Err(());
        }
        let first = self.parse_compare(depth)?;
        if matches!(self.peek().map(|t| &t.kind), Some(PyTokKind::Comma)) {
            let start = first.start;
            let mut end = first.end;
            let mut elts = vec![first];
            while matches!(self.peek().map(|t| &t.kind), Some(PyTokKind::Comma)) {
                let comma_tok = self.next_tok().ok_or(())?;
                end = comma_tok.end;
                if self.pos >= self.tokens.len() {
                    break;
                }
                let next_elt = self.parse_compare(depth + 1)?;
                end = next_elt.end;
                elts.push(next_elt);
                if elts.len() > MAX_COLLECTION_LENGTH + 1 {
                    return Err(());
                }
            }
            return Ok(PyAstNode {
                kind: PyAstKind::Tuple(elts),
                start,
                end,
            });
        }
        Ok(first)
    }

    fn parse_compare(&mut self, depth: usize) -> Result<PyAstNode, ()> {
        let left = self.parse_atom_or_unary(depth)?;
        let op = match self.peek().map(|t| &t.kind) {
            Some(PyTokKind::EqEq) => Some(PyCmpOp::Eq),
            Some(PyTokKind::Gt) => Some(PyCmpOp::Gt),
            Some(PyTokKind::Lt) => Some(PyCmpOp::Lt),
            Some(PyTokKind::GtEq) => Some(PyCmpOp::GtE),
            Some(PyTokKind::LtEq) => Some(PyCmpOp::LtE),
            _ => None,
        };
        if let Some(cmp_op) = op {
            self.next_tok();
            let right = self.parse_atom_or_unary(depth + 1)?;
            // Reject chained comparisons like `a < b < c`
            if matches!(
                self.peek().map(|t| &t.kind),
                Some(
                    PyTokKind::EqEq
                        | PyTokKind::Gt
                        | PyTokKind::Lt
                        | PyTokKind::GtEq
                        | PyTokKind::LtEq
                )
            ) {
                return Err(());
            }
            let start = left.start;
            let end = right.end;
            return Ok(PyAstNode {
                kind: PyAstKind::Compare {
                    left: Box::new(left),
                    op: cmp_op,
                    right: Box::new(right),
                },
                start,
                end,
            });
        }
        Ok(left)
    }

    fn parse_atom_or_unary(&mut self, depth: usize) -> Result<PyAstNode, ()> {
        if depth > MAX_RECURSION_DEPTH + 4 {
            return Err(());
        }
        let tok = self.peek().ok_or(())?;
        match &tok.kind {
            PyTokKind::Plus | PyTokKind::Minus => {
                let op_tok = self.next_tok().ok_or(())?;
                let is_neg = matches!(op_tok.kind, PyTokKind::Minus);
                let operand = self.parse_atom_or_unary(depth + 1)?;
                let start = op_tok.start;
                let end = operand.end;
                Ok(PyAstNode {
                    kind: PyAstKind::Unary {
                        is_neg,
                        operand: Box::new(operand),
                    },
                    start,
                    end,
                })
            }
            PyTokKind::Int(v) => {
                let t = self.next_tok().ok_or(())?;
                Ok(PyAstNode {
                    kind: PyAstKind::Int(*v),
                    start: t.start,
                    end: t.end,
                })
            }
            PyTokKind::OutOfRangeInt => {
                let t = self.next_tok().ok_or(())?;
                Ok(PyAstNode {
                    kind: PyAstKind::OutOfRangeInt,
                    start: t.start,
                    end: t.end,
                })
            }
            PyTokKind::Float(f) => {
                let t = self.next_tok().ok_or(())?;
                Ok(PyAstNode {
                    kind: PyAstKind::Float(*f),
                    start: t.start,
                    end: t.end,
                })
            }
            PyTokKind::Str(_) => {
                let first_t = self.next_tok().ok_or(())?;
                let mut combined = match &first_t.kind {
                    PyTokKind::Str(s) => s.clone(),
                    _ => unreachable!(),
                };
                let mut end = first_t.end;
                // Adjacent string literal concatenation in Python (`"a" "b"`)
                while let Some(PyTok {
                    kind: PyTokKind::Str(next_s),
                    end: next_end,
                    ..
                }) = self.peek()
                {
                    combined.push_str(next_s);
                    end = *next_end;
                    self.next_tok();
                }
                Ok(PyAstNode {
                    kind: PyAstKind::Str(combined),
                    start: first_t.start,
                    end,
                })
            }
            PyTokKind::BytesLit => {
                let first_t = self.next_tok().ok_or(())?;
                let mut end = first_t.end;
                while let Some(PyTok {
                    kind: PyTokKind::BytesLit,
                    end: next_end,
                    ..
                }) = self.peek()
                {
                    end = *next_end;
                    self.next_tok();
                }
                Ok(PyAstNode {
                    kind: PyAstKind::Bytes,
                    start: first_t.start,
                    end,
                })
            }
            PyTokKind::Ident(ident) => {
                let t = self.next_tok().ok_or(())?;
                match ident.as_str() {
                    "True" | "False" => Ok(PyAstNode {
                        kind: PyAstKind::Bool,
                        start: t.start,
                        end: t.end,
                    }),
                    "None" => Ok(PyAstNode {
                        kind: PyAstKind::None,
                        start: t.start,
                        end: t.end,
                    }),
                    name if is_python_keyword(name) => Err(()),
                    name => {
                        if matches!(self.peek().map(|p| &p.kind), Some(PyTokKind::LParen)) {
                            self.parse_call(name.to_string(), t.start, depth + 1)
                        } else {
                            Ok(PyAstNode {
                                kind: PyAstKind::Name(name.to_string()),
                                start: t.start,
                                end: t.end,
                            })
                        }
                    }
                }
            }
            PyTokKind::LParen => self.parse_paren_or_tuple(depth + 1),
            PyTokKind::LBracket => self.parse_list(depth + 1),
            PyTokKind::LBrace => self.parse_set_or_dict(depth + 1),
            _ => Err(()),
        }
    }

    fn parse_call(&mut self, func: String, start: usize, depth: usize) -> Result<PyAstNode, ()> {
        self.next_tok(); // consume '('
        let mut args = Vec::new();
        let mut keywords = Vec::new();
        let mut seen_kw = false;

        if let Some(PyTok {
            kind: PyTokKind::RParen,
            end,
            ..
        }) = self.peek()
        {
            let end_pos = *end;
            self.next_tok();
            return Ok(PyAstNode {
                kind: PyAstKind::Call {
                    func,
                    args,
                    keywords,
                },
                start,
                end: end_pos,
            });
        }

        loop {
            // Check keyword argument `ident = expr`
            let is_kw = matches!(
                (self.tokens.get(self.pos), self.tokens.get(self.pos + 1)),
                (
                    Some(PyTok {
                        kind: PyTokKind::Ident(_),
                        ..
                    }),
                    Some(PyTok {
                        kind: PyTokKind::Assign,
                        ..
                    })
                )
            );
            if is_kw {
                seen_kw = true;
                let kw_tok = self.next_tok().ok_or(())?;
                let kw_name = match &kw_tok.kind {
                    PyTokKind::Ident(s) if !is_python_keyword(s) => s.clone(),
                    _ => return Err(()),
                };
                self.next_tok(); // consume '='
                let val_node = self.parse_compare(depth + 1)?;
                if keywords.iter().any(|(k, _)| k == &kw_name) {
                    return Err(());
                }
                keywords.push((kw_name, val_node));
            } else {
                if seen_kw {
                    return Err(());
                }
                let arg_node = self.parse_compare(depth + 1)?;
                args.push(arg_node);
            }

            if args.len() > MAX_COLLECTION_LENGTH || keywords.len() > MAX_COLLECTION_LENGTH {
                return Err(());
            }

            match self.peek() {
                Some(PyTok {
                    kind: PyTokKind::Comma,
                    ..
                }) => {
                    self.next_tok();
                    if let Some(PyTok {
                        kind: PyTokKind::RParen,
                        end,
                        ..
                    }) = self.peek()
                    {
                        let end_pos = *end;
                        self.next_tok();
                        return Ok(PyAstNode {
                            kind: PyAstKind::Call {
                                func,
                                args,
                                keywords,
                            },
                            start,
                            end: end_pos,
                        });
                    }
                }
                Some(PyTok {
                    kind: PyTokKind::RParen,
                    end,
                    ..
                }) => {
                    let end_pos = *end;
                    self.next_tok();
                    return Ok(PyAstNode {
                        kind: PyAstKind::Call {
                            func,
                            args,
                            keywords,
                        },
                        start,
                        end: end_pos,
                    });
                }
                _ => return Err(()),
            }
        }
    }

    fn parse_paren_or_tuple(&mut self, depth: usize) -> Result<PyAstNode, ()> {
        let open_tok = self.next_tok().ok_or(())?;
        let start = open_tok.start;
        if let Some(PyTok {
            kind: PyTokKind::RParen,
            end,
            ..
        }) = self.peek()
        {
            let end_pos = *end;
            self.next_tok();
            return Ok(PyAstNode {
                kind: PyAstKind::Tuple(Vec::new()),
                start,
                end: end_pos,
            });
        }

        let mut first = self.parse_compare(depth)?;
        if let Some(PyTok {
            kind: PyTokKind::RParen,
            end,
            ..
        }) = self.peek()
        {
            let end_pos = *end;
            self.next_tok();
            first.start = start;
            first.end = end_pos;
            return Ok(first);
        }

        let mut elts = vec![first];
        while matches!(self.peek().map(|t| &t.kind), Some(PyTokKind::Comma)) {
            self.next_tok();
            if let Some(PyTok {
                kind: PyTokKind::RParen,
                end,
                ..
            }) = self.peek()
            {
                let end_pos = *end;
                self.next_tok();
                return Ok(PyAstNode {
                    kind: PyAstKind::Tuple(elts),
                    start,
                    end: end_pos,
                });
            }
            let next_elt = self.parse_compare(depth)?;
            elts.push(next_elt);
            if elts.len() > MAX_COLLECTION_LENGTH + 1 {
                return Err(());
            }
        }

        if let Some(PyTok {
            kind: PyTokKind::RParen,
            end,
            ..
        }) = self.peek()
        {
            let end_pos = *end;
            self.next_tok();
            Ok(PyAstNode {
                kind: PyAstKind::Tuple(elts),
                start,
                end: end_pos,
            })
        } else {
            Err(())
        }
    }

    fn parse_list(&mut self, depth: usize) -> Result<PyAstNode, ()> {
        let open_tok = self.next_tok().ok_or(())?;
        let start = open_tok.start;
        let mut elts = Vec::new();
        if let Some(PyTok {
            kind: PyTokKind::RBracket,
            end,
            ..
        }) = self.peek()
        {
            let end_pos = *end;
            self.next_tok();
            return Ok(PyAstNode {
                kind: PyAstKind::List(elts),
                start,
                end: end_pos,
            });
        }
        loop {
            let elt = self.parse_compare(depth)?;
            elts.push(elt);
            if elts.len() > MAX_COLLECTION_LENGTH + 1 {
                return Err(());
            }
            match self.peek() {
                Some(PyTok {
                    kind: PyTokKind::Comma,
                    ..
                }) => {
                    self.next_tok();
                    if let Some(PyTok {
                        kind: PyTokKind::RBracket,
                        end,
                        ..
                    }) = self.peek()
                    {
                        let end_pos = *end;
                        self.next_tok();
                        return Ok(PyAstNode {
                            kind: PyAstKind::List(elts),
                            start,
                            end: end_pos,
                        });
                    }
                }
                Some(PyTok {
                    kind: PyTokKind::RBracket,
                    end,
                    ..
                }) => {
                    let end_pos = *end;
                    self.next_tok();
                    return Ok(PyAstNode {
                        kind: PyAstKind::List(elts),
                        start,
                        end: end_pos,
                    });
                }
                _ => return Err(()),
            }
        }
    }

    fn parse_set_or_dict(&mut self, depth: usize) -> Result<PyAstNode, ()> {
        let open_tok = self.next_tok().ok_or(())?;
        let start = open_tok.start;
        if let Some(PyTok {
            kind: PyTokKind::RBrace,
            end,
            ..
        }) = self.peek()
        {
            let end_pos = *end;
            self.next_tok();
            return Ok(PyAstNode {
                kind: PyAstKind::Dict(Vec::new()),
                start,
                end: end_pos,
            });
        }

        let first = self.parse_compare(depth)?;
        if matches!(self.peek().map(|t| &t.kind), Some(PyTokKind::Colon)) {
            self.next_tok(); // consume ':'
            let first_val = self.parse_compare(depth)?;
            let mut pairs = vec![(first, first_val)];
            while matches!(self.peek().map(|t| &t.kind), Some(PyTokKind::Comma)) {
                self.next_tok();
                if let Some(PyTok {
                    kind: PyTokKind::RBrace,
                    end,
                    ..
                }) = self.peek()
                {
                    let end_pos = *end;
                    self.next_tok();
                    return Ok(PyAstNode {
                        kind: PyAstKind::Dict(pairs),
                        start,
                        end: end_pos,
                    });
                }
                let k = self.parse_compare(depth)?;
                if !matches!(self.peek().map(|t| &t.kind), Some(PyTokKind::Colon)) {
                    return Err(());
                }
                self.next_tok();
                let v = self.parse_compare(depth)?;
                pairs.push((k, v));
                if pairs.len() > MAX_COLLECTION_LENGTH + 1 {
                    return Err(());
                }
            }
            if let Some(PyTok {
                kind: PyTokKind::RBrace,
                end,
                ..
            }) = self.peek()
            {
                let end_pos = *end;
                self.next_tok();
                Ok(PyAstNode {
                    kind: PyAstKind::Dict(pairs),
                    start,
                    end: end_pos,
                })
            } else {
                Err(())
            }
        } else {
            let mut elts = vec![first];
            while matches!(self.peek().map(|t| &t.kind), Some(PyTokKind::Comma)) {
                self.next_tok();
                if let Some(PyTok {
                    kind: PyTokKind::RBrace,
                    end,
                    ..
                }) = self.peek()
                {
                    let end_pos = *end;
                    self.next_tok();
                    return Ok(PyAstNode {
                        kind: PyAstKind::Set(elts),
                        start,
                        end: end_pos,
                    });
                }
                let elt = self.parse_compare(depth)?;
                elts.push(elt);
                if elts.len() > MAX_COLLECTION_LENGTH + 1 {
                    return Err(());
                }
            }
            if let Some(PyTok {
                kind: PyTokKind::RBrace,
                end,
                ..
            }) = self.peek()
            {
                let end_pos = *end;
                self.next_tok();
                Ok(PyAstNode {
                    kind: PyAstKind::Set(elts),
                    start,
                    end: end_pos,
                })
            } else {
                Err(())
            }
        }
    }
}

pub(super) fn parse_py_eval(expr: &str) -> Result<PyAstNode, ()> {
    let tokens = tokenize_py_expr(expr)?;
    if tokens.is_empty() {
        return Err(());
    }
    let mut parser = PyParser::new(&tokens);
    parser.parse_eval_expr()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_parse_py_eval_call_and_comparison() {
        let node = parse_py_eval("solve(1, k=2) == [3, 4]").unwrap();
        match node.kind {
            PyAstKind::Compare { op, .. } => assert_eq!(op, PyCmpOp::Eq),
            other => panic!("Expected Compare node, got {:?}", other),
        }
    }

    #[test]
    fn test_parse_py_eval_rejects_trailing_tokens_and_deep_nesting() {
        assert!(parse_py_eval("solve(1) extra").is_err());
        let deep = format!("{}1{}", "(".repeat(45), ")".repeat(45));
        assert!(parse_py_eval(&deep).is_err());
    }
}
