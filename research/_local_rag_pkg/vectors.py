"""Vector math, chunking, and passage sanitization for research.local_rag."""

from __future__ import annotations

import array
import importlib
import logging
import math
import operator
import os
import re
import struct
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from research.data_verifier import DataVerifier
from research.ingest import wrap_untrusted_envelope

_np: Any
try:
    _np = importlib.import_module("numpy")
except ImportError:
    _np = None

_log = logging.getLogger("research.local_rag")

DEFAULT_RAG_CHAR_BUDGET = 12000
DEFAULT_CHUNK_SIZE = 1200
DEFAULT_CHUNK_OVERLAP = 200
DEFAULT_TOP_K = 6

EmbedFn = Callable[[list[str]], tuple[list[list[float]] | None, str]]

_MD_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
_SECTION_HEADING_RE = re.compile(
    r"^\s*((?:Section|Chapter|Part|Appendix)\s+[A-Za-z0-9]+(?:\.[0-9]+)*[:.\-\s]+.{2,90}|"
    r"\d+(?:\.\d+){1,3}\.?\s+[A-Z][^\n]{2,80})\s*$"
)
_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_]{2,}")
_STOP_WORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "that",
        "this",
        "with",
        "from",
        "are",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "how",
        "why",
        "does",
        "did",
        "can",
        "could",
        "should",
        "would",
        "will",
        "have",
        "has",
        "had",
        "not",
        "but",
        "about",
        "into",
        "than",
        "then",
        "them",
        "they",
        "their",
        "there",
        "these",
        "those",
        "your",
        "you",
        "our",
        "out",
        "all",
        "any",
        "also",
        "more",
        "most",
        "some",
        "such",
        "only",
        "just",
        "very",
        "please",
        "explain",
        "summarize",
        "describe",
        "tell",
    }
)


@dataclass(frozen=True)
class ChunkDraft:
    """In-memory representation of a heading-aware overlapping text chunk."""

    chunk_index: int
    heading: str
    text: str
    char_start: int
    char_end: int
    token_est: int


def get_rag_db_path() -> Path:
    """Resolve the persistent SQLite RAG database path under ~/.pai/knowledge/."""
    env_path = os.environ.get("PAI_RAG_DB_PATH", "").strip()
    if env_path:
        p = Path(env_path).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    db_path = Path.home() / ".pai" / "knowledge" / "rag.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return db_path


_IS_BIG_ENDIAN = sys.byteorder == "big"
_FLOAT32_ARRAY_OK = array.array("f").itemsize == 4
_VECTOR_BATCH_SIZE = 256
_RRF_K = 60
DEFAULT_VECTOR_CACHE_MAX_BYTES = 128 * 1024 * 1024
_DOC_ID_BATCH_SIZE = 500


@dataclass(frozen=True)
class _CachedDocVectors:
    """Pre-normalized float32 vectors for one (doc_id, embedding_dim, embedding_model)."""

    chunk_ids: tuple[int, ...]
    chunk_indices: tuple[int, ...]
    unit_arrays: tuple[Sequence[float], ...]
    np_matrix: Any
    has_invalid_blobs: bool
    byte_size: int


def _is_vectorized_numpy(np_mod: Any) -> bool:
    """Return True when np_mod supports vectorized 2D float32 matrix multiplication."""
    return (
        np_mod is not None
        and callable(getattr(np_mod, "empty", None))
        and callable(getattr(np_mod, "matmul", None))
        and callable(getattr(np_mod, "isfinite", None))
        and hasattr(np_mod, "ndarray")
    )


def _build_unit_vector_array(
    blob: Any, expected_bytes: int, stored_norm: Any
) -> Sequence[float] | None:
    """Unpack a float32 BLOB and return a unit-normalized array('f') (or tuple fallback)."""
    vec = _unpack_vector_array(blob, expected_bytes)
    if vec is None:
        return None
    try:
        norm = float(stored_norm or 0.0)
    except (TypeError, ValueError):
        norm = 0.0
    if norm <= 0.0 or not math.isfinite(norm):
        norm = _vector_norm(vec)
        if norm <= 0.0:
            return None
    if abs(norm - 1.0) <= 1e-6:
        return vec
    inv_norm = 1.0 / norm
    if _FLOAT32_ARRAY_OK:
        return array.array("f", map(inv_norm.__mul__, vec))
    return tuple(map(inv_norm.__mul__, vec))


def _build_unit_numpy_row(
    blob: Any,
    expected_bytes: int,
    stored_norm: Any,
    np_mod: Any,
    np_dtype: Any,
) -> Any | None:
    """Unpack a float32 BLOB into a unit-normalized 1D float32 NumPy vector."""
    if (
        expected_bytes <= 0
        or not isinstance(blob, (bytes, bytearray, memoryview))
        or len(blob) != expected_bytes
    ):
        return None
    try:
        norm = float(stored_norm or 0.0)
    except (TypeError, ValueError):
        norm = 0.0
    vec_np = np_mod.frombuffer(blob, dtype=np_dtype)
    if norm <= 0.0 or not math.isfinite(norm):
        norm = float(np_mod.linalg.norm(vec_np))
        if norm <= 0.0 or not math.isfinite(norm):
            return None
    unit = (vec_np / norm).astype(np_mod.float32, copy=False)
    if not bool(np_mod.all(np_mod.isfinite(unit))):
        return None
    return unit


def _build_numpy_matrix_from_arrays(
    unit_arrays: Sequence[Sequence[float]], dim: int, np_mod: Any
) -> Any:
    """Pack cached stdlib float32 unit arrays into a contiguous (N, dim) float32 matrix."""
    mat = np_mod.empty((len(unit_arrays), dim), dtype=np_mod.float32)
    for idx, vec in enumerate(unit_arrays):
        mat[idx] = vec
    return mat


def _resolve_active_embed_model(embed_fn: EmbedFn | None) -> str | None:
    """Return the active embedding model name if exposed without running inference."""
    if not callable(embed_fn):
        return None
    for attr in ("embedding_model", "model_name"):
        val = getattr(embed_fn, attr, None)
        if isinstance(val, str) and val.strip():
            return val.strip()
    fn_dict = getattr(embed_fn, "__dict__", None)
    if isinstance(fn_dict, dict):
        get_model = fn_dict.get("get_model_name")
        if callable(get_model):
            try:
                val = get_model()
                if isinstance(val, str) and val.strip():
                    return val.strip()
            except Exception:
                _log.debug(
                    "local_rag: get_model_name() failed",
                    exc_info=True,
                )
    return None


def _prepare_batch_embed_fn(embed_fn: EmbedFn) -> EmbedFn | None:
    """Hoist prepare_batch() if exposed on embed_fn; returns None if unavailable."""
    batch_embed_fn: EmbedFn | None = embed_fn
    fn_dict = getattr(embed_fn, "__dict__", None)
    prepare_batch = fn_dict.get("prepare_batch") if isinstance(fn_dict, dict) else None
    if callable(prepare_batch):
        batch_embed_fn = prepare_batch()
    return batch_embed_fn if callable(batch_embed_fn) else None


def _compute_embeddings_in_batches(
    texts: Sequence[str],
    batch_embed_fn: EmbedFn,
    batch_size: int = 16,
) -> tuple[list[list[float]] | None, str]:
    """Compute embeddings for texts in fixed-size batches using batch_embed_fn."""
    if not texts:
        return [], ""
    batch_vectors: list[list[float]] = []
    embed_model_used = ""
    for i in range(0, len(texts), batch_size):
        batch_texts = list(texts[i : i + batch_size])
        vecs, model_used = batch_embed_fn(batch_texts)
        if vecs is None or not isinstance(vecs, list) or len(vecs) != len(batch_texts):
            return None, ""
        batch_vectors.extend(vecs)
        if model_used:
            embed_model_used = str(model_used).strip()
    if len(batch_vectors) != len(texts):
        return None, ""
    return batch_vectors, embed_model_used


def _dot_product_fallback(a: Sequence[float], b: Sequence[float]) -> float:
    """Compute dot product on Python versions without math.sumprod."""
    return float(sum(map(operator.mul, a, b)))


_dot_product = getattr(math, "sumprod", _dot_product_fallback)


def _vector_norm(vec: Sequence[float]) -> float:
    """Compute finite L2 norm of a vector, returning 0.0 for empty/zero/non-finite."""
    if not vec:
        return 0.0
    sq_sum = float(_dot_product(vec, vec))
    if sq_sum <= 0.0 or not math.isfinite(sq_sum):
        return 0.0
    norm = math.sqrt(sq_sum)
    return norm if math.isfinite(norm) else 0.0


def _pack_vector(vec: Sequence[float]) -> bytes:
    """Pack a sequence of floats into compact little-endian float32 bytes."""
    if _FLOAT32_ARRAY_OK:
        arr = array.array("f", (float(v) for v in vec))
        if _IS_BIG_ENDIAN:
            arr.byteswap()
        return arr.tobytes()
    return struct.pack(f"<{len(vec)}f", *(float(v) for v in vec))


def _unpack_vector_array(blob: Any, expected_bytes: int) -> Sequence[float] | None:
    """Unpack little-endian float32 bytes into an array('f') (or tuple fallback)."""
    if (
        expected_bytes <= 0
        or not isinstance(blob, (bytes, bytearray, memoryview))
        or len(blob) != expected_bytes
    ):
        return None
    if _FLOAT32_ARRAY_OK:
        arr = array.array("f")
        arr.frombytes(blob)
        if _IS_BIG_ENDIAN:
            arr.byteswap()
        return arr
    dim = expected_bytes // 4
    return struct.unpack(f"<{dim}f", blob)


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Compute cosine similarity between two equal-length vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    na = float(_dot_product(a, a))
    nb = float(_dot_product(b, b))
    if na <= 0.0 or nb <= 0.0 or not (math.isfinite(na) and math.isfinite(nb)):
        return 0.0
    cos = float(_dot_product(a, b)) / (math.sqrt(na) * math.sqrt(nb))
    return cos if math.isfinite(cos) else 0.0


def _prepare_query_unit_vector(
    query_vec: Sequence[float], np_mod: Any = None
) -> Any | None:
    """Normalize query_vec to unit L2 length once before candidate scoring."""
    if not query_vec:
        return None
    if np_mod is not None:
        q_arr = np_mod.asarray(query_vec, dtype=np_mod.float64)
        q_norm = float(np_mod.linalg.norm(q_arr))
        if q_norm <= 0.0 or not math.isfinite(q_norm):
            return None
        return (q_arr / q_norm).astype(np_mod.float32, copy=False)
    q_norm = _vector_norm(query_vec)
    if q_norm <= 0.0:
        return None
    return [float(x) / q_norm for x in query_vec]


def _score_vector_blob(
    blob: Any,
    expected_bytes: int,
    stored_norm: Any,
    q_unit: Any,
    np_mod: Any = None,
    np_dtype: Any = None,
) -> float | None:
    """Score a stored float32 BLOB against a pre-normalized query vector."""
    if (
        expected_bytes <= 0
        or not isinstance(blob, (bytes, bytearray, memoryview))
        or len(blob) != expected_bytes
    ):
        return None
    try:
        norm = float(stored_norm or 0.0)
    except (TypeError, ValueError):
        norm = 0.0

    if np_mod is not None:
        dtype = np_dtype if np_dtype is not None else np_mod.dtype("<f4")
        vec_np = np_mod.frombuffer(blob, dtype=dtype)
        if norm <= 0.0 or not math.isfinite(norm):
            norm = float(np_mod.linalg.norm(vec_np))
            if norm <= 0.0 or not math.isfinite(norm):
                return None
        dot = float(np_mod.dot(q_unit, vec_np))
    else:
        vec = _unpack_vector_array(blob, expected_bytes)
        if vec is None:
            return None
        if norm <= 0.0 or not math.isfinite(norm):
            norm = _vector_norm(vec)
            if norm <= 0.0:
                return None
        dot = float(_dot_product(q_unit, vec))

    cos = dot / norm
    if not math.isfinite(cos):
        return None
    return cos


def _detect_heading(line: str) -> str | None:
    """Return clean heading text if the line looks like a Markdown or section header."""
    m = _MD_HEADING_RE.match(line)
    if m:
        return m.group(2).strip()[:120]
    m2 = _SECTION_HEADING_RE.match(line)
    if m2:
        return m2.group(1).strip()[:120]
    return None


def _find_split_point(text: str, start: int, target_end: int) -> int:
    """Find a clean boundary near target_end preferring paragraph, sentence, or word."""
    n = len(text)
    if target_end >= n:
        return n
    min_cut = start + max(1, (target_end - start) // 2)
    window = text[min_cut:target_end]

    # 1. Paragraph break
    para = window.rfind("\n\n")
    if para != -1:
        return min_cut + para + 2

    # 2. Single newline
    nl = window.rfind("\n")
    if nl != -1:
        return min_cut + nl + 1

    # 3. Sentence break
    for sep in (". ", "? ", "! "):
        sent = window.rfind(sep)
        if sent != -1:
            return min_cut + sent + len(sep)

    # 4. Whitespace boundary
    ws = window.rfind(" ")
    if ws != -1:
        return min_cut + ws + 1

    return target_end


def chunk_document_text(
    text: str,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> list[ChunkDraft]:
    """Split document text into overlapping, heading-aware chunks."""
    clean = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not clean:
        return []

    chunk_size = max(200, int(chunk_size))
    chunk_overlap = max(0, min(int(chunk_overlap), chunk_size // 2))

    # Segment into heading-labelled sections first
    sections: list[tuple[str, str, int]] = []
    current_heading = ""
    buf_lines: list[str] = []
    sec_start = 0
    cursor = 0

    for raw_line in clean.splitlines(keepends=True):
        detected = _detect_heading(raw_line.rstrip("\n"))
        if detected and buf_lines:
            sec_text = "".join(buf_lines).strip()
            if sec_text:
                sections.append((current_heading, sec_text, sec_start))
            buf_lines = [raw_line]
            current_heading = detected
            sec_start = cursor
        else:
            if detected and not current_heading:
                current_heading = detected
            buf_lines.append(raw_line)
        cursor += len(raw_line)

    if buf_lines:
        sec_text = "".join(buf_lines).strip()
        if sec_text:
            sections.append((current_heading, sec_text, sec_start))

    drafts: list[ChunkDraft] = []
    chunk_idx = 0

    for heading, sec_text, base_offset in sections:
        if len(sec_text) <= chunk_size:
            chunk_idx += 1
            drafts.append(
                ChunkDraft(
                    chunk_index=chunk_idx,
                    heading=heading,
                    text=sec_text,
                    char_start=base_offset,
                    char_end=base_offset + len(sec_text),
                    token_est=max(1, len(sec_text) // 4),
                )
            )
            continue

        pos = 0
        sec_len = len(sec_text)
        while pos < sec_len:
            end = _find_split_point(sec_text, pos, pos + chunk_size)
            if end <= pos:
                end = min(sec_len, pos + chunk_size)
            piece = sec_text[pos:end].strip()
            if piece:
                chunk_idx += 1
                drafts.append(
                    ChunkDraft(
                        chunk_index=chunk_idx,
                        heading=heading,
                        text=piece,
                        char_start=base_offset + pos,
                        char_end=base_offset + end,
                        token_est=max(1, len(piece) // 4),
                    )
                )
            if end >= sec_len:
                break
            next_pos = max(pos + 1, end - chunk_overlap)
            # Snap overlap start forward to a whitespace boundary so words aren't clipped
            if (
                next_pos > pos
                and next_pos < sec_len
                and not sec_text[next_pos].isspace()
            ):
                ws_ahead = sec_text.find(" ", next_pos, min(sec_len, next_pos + 40))
                if ws_ahead != -1:
                    next_pos = ws_ahead + 1
            pos = next_pos

    return drafts


def _build_safe_fts5_query(query: str) -> tuple[str, list[str]]:
    """Convert arbitrary user text into a safe FTS5 MATCH expression and token list."""
    raw_tokens = [t.lower() for t in _FTS_TOKEN_RE.findall(query or "")]
    filtered = [t for t in raw_tokens if t not in _STOP_WORDS]
    tokens = filtered if filtered else raw_tokens
    # Deduplicate preserving order and cap to 24 tokens
    seen: set[str] = set()
    uniq: list[str] = []
    for tok in tokens:
        if tok not in seen:
            seen.add(tok)
            uniq.append(tok)
            if len(uniq) >= 24:
                break
    if not uniq:
        return "", []
    # Quote each token so FTS5 operators/punctuation can never trigger syntax errors
    fts_expr = " OR ".join(f'"{tok}"' for tok in uniq)
    return fts_expr, uniq


def sanitize_and_envelope_passages(
    passages: Sequence[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]], int]:
    """Sanitize retrieved RAG chunks via DataVerifier and wrap in nonce envelopes.

    Chunks triggering DataVerifier prompt-injection heuristics are rejected
    fail-closed. Clean passages are wrapped with ``wrap_untrusted_envelope``.
    Returns ``(assembled_context, accepted_citations, rejected_count)``.
    """
    verifier = DataVerifier(
        min_quality_threshold=0.0,
        min_chars=1,
        injection_policy="flag",
    )
    envelopes: list[str] = []
    citations: list[dict[str, Any]] = []
    rejected_count = 0

    for item in passages:
        raw_text = str(item.get("text") or "").strip()
        if not raw_text:
            continue
        filename = str(item.get("filename") or "document")
        chunk_index = int(item.get("chunk_index") or 1)
        heading = str(item.get("heading") or "").strip()
        score = round(float(item.get("score") or 0.0), 4)

        verified = verifier.sanitize_and_verify(raw_text, source=filename)
        if verified.injection_flags:
            rejected_count += 1
            _log.warning(
                "local_rag: rejected chunk %s:%d due to injection flags %s",
                filename,
                chunk_index,
                verified.injection_flags,
            )
            continue

        # DataVerifier may mark very short or symbol-heavy code/table chunks invalid
        # despite zero injection flags; fall back to its safe HTML/text extractor.
        clean_text = (
            verified.sanitized_text
            if verified.is_valid and verified.sanitized_text
            else verifier._extract_text(raw_text)
        ).strip()
        if not clean_text:
            continue
        # Re-check extracted text for injection patterns as defense in depth
        if verifier._scan_injection(clean_text):
            rejected_count += 1
            continue

        header_parts = [filename, f"Chunk {chunk_index}"]
        if heading:
            header_parts.append(heading)
        if item.get("collection_name"):
            header_parts.append(f"Collection: {item['collection_name']}")
        header = " | ".join(header_parts)

        envelopes.append(wrap_untrusted_envelope(clean_text, header=header))

        excerpt = re.sub(r"\s+", " ", clean_text).strip()
        if len(excerpt) > 260:
            excerpt = excerpt[:257].rstrip() + "..."

        citations.append(
            {
                "doc_id": str(item.get("doc_id") or ""),
                "filename": filename,
                "chunk_index": chunk_index,
                "heading": heading,
                "score": score,
                "excerpt": excerpt,
                "collection_id": str(item.get("collection_id") or ""),
                "collection_name": str(item.get("collection_name") or ""),
                "retrieval_mode": str(item.get("retrieval_mode") or "fts5_bm25"),
            }
        )

    return "\n\n".join(envelopes), citations, rejected_count
