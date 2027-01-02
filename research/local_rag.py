"""Local-First SQLite RAG Store & Retrieval Engine for HUGUR Studio.

Provides offline document indexing, heading-aware overlapping chunking,
SQLite FTS5 BM25 lexical retrieval, float32 cosine vector similarity via
local Ollama / llama-server embeddings, and prompt-injection defense using
``DataVerifier`` and cryptographic nonce-isolated ``wrap_untrusted_envelope``.

Storage convention:
  - ``~/.pai/knowledge/rag.db`` (overridable via ``PAI_RAG_DB_PATH``).
  - Pure Python standard library (``sqlite3``, ``struct``, ``hashlib``, ``math``).
  - Zero external network calls.
"""

from __future__ import annotations

import array
import hashlib
import heapq
import importlib
import logging
import math
import operator
import os
import re
import sqlite3
import struct
import sys
import threading
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from research import ephemeral_policy
from research.data_verifier import DataVerifier
from research.ingest import wrap_untrusted_envelope

_np: Any
try:
    _np = importlib.import_module("numpy")
except ImportError:
    _np = None

_log = logging.getLogger(__name__)

DEFAULT_RAG_CHAR_BUDGET = 12000
DEFAULT_CHUNK_SIZE = 1200
DEFAULT_CHUNK_OVERLAP = 200
DEFAULT_TOP_K = 6
_REINDEX_DOC_PAGE_SIZE = 32
_REINDEX_EMBED_BATCH_SIZE = 16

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


@dataclass(slots=True)
class _PendingReindexDoc:
    doc_id: str
    collection_id: str | None
    mode: Literal["rechunk", "reembed"]
    texts: list[str]
    items: list[Any]
    vectors: list[list[float] | None]
    embedded_count: int = 0
    embed_model_used: str = ""
    failed: bool = False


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


class LocalRAGStore:
    """Thread-safe SQLite + FTS5 + float32 vector store for local documents."""

    def __init__(
        self,
        db_path: Path | None = None,
        *,
        vector_cache_max_bytes: int = DEFAULT_VECTOR_CACHE_MAX_BYTES,
    ) -> None:
        self.db_path: Path = Path(db_path) if db_path is not None else get_rag_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._cache_lock = threading.Lock()
        self._vector_cache_max_bytes = max(0, int(vector_cache_max_bytes))
        self._vector_cache: OrderedDict[tuple[str, int, str], _CachedDocVectors] = (
            OrderedDict()
        )
        self._vector_cache_bytes: int = 0
        self._vector_cache_data_version: int | None = None
        self._vector_cache_db_fp: tuple[Any, ...] | None = None
        self._cache_generation: int = 0
        self._init_schema()
        self._vector_cache_db_fp = self._db_write_fingerprint()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _db_write_fingerprint(self) -> tuple[Any, ...]:
        """Compute a lightweight, handle-free fingerprint of DB and WAL state."""

        def _stat_sig(p: Path) -> tuple[int, int, int] | None:
            try:
                st = os.stat(p)
                return (st.st_mtime_ns, st.st_size, st.st_ino)
            except OSError:
                return None

        db_sig = _stat_sig(self.db_path)
        wal_path = Path(f"{self.db_path}-wal")
        wal_sig = _stat_sig(wal_path)
        if wal_sig is not None and wal_sig[1] == 0:
            wal_sig = None
        db_hdr = b""
        if db_sig is not None and db_sig[1] >= 32:
            try:
                with open(self.db_path, "rb") as f:
                    f.seek(24)
                    db_hdr = f.read(8)
            except OSError:
                db_hdr = b""
        wal_hdr = b""
        if wal_sig is not None and wal_sig[1] >= 24:
            try:
                with open(wal_path, "rb") as f:
                    f.seek(16)
                    wal_hdr = f.read(8)
            except OSError:
                wal_hdr = b""
        return (db_sig, wal_sig, db_hdr, wal_hdr)

    def _clear_vector_cache_locked(self) -> None:
        self._vector_cache.clear()
        self._vector_cache_bytes = 0
        self._cache_generation += 1

    def _invalidate_doc_cache_locked(self, doc_ids: Iterable[str]) -> None:
        target_ids = {str(d) for d in doc_ids if d}
        if not target_ids:
            self._cache_generation += 1
            return
        stale_keys = [k for k in self._vector_cache if k[0] in target_ids]
        for k in stale_keys:
            evicted = self._vector_cache.pop(k)
            self._vector_cache_bytes -= evicted.byte_size
        self._cache_generation += 1

    def _before_internal_write_locked(self) -> None:
        db_fp = self._db_write_fingerprint()
        with self._cache_lock:
            if (
                self._vector_cache_db_fp is not None
                and db_fp != self._vector_cache_db_fp
            ):
                self._clear_vector_cache_locked()

    def _after_internal_write_locked(self, doc_ids: Iterable[str]) -> None:
        db_fp = self._db_write_fingerprint()
        with self._cache_lock:
            self._invalidate_doc_cache_locked(doc_ids)
            self._vector_cache_db_fp = db_fp

    def _sync_external_writes_locked(
        self, data_version: int | None, db_fp: tuple[Any, ...]
    ) -> None:
        version_changed = (
            data_version is not None
            and self._vector_cache_data_version is not None
            and data_version != self._vector_cache_data_version
        )
        fp_changed = (
            self._vector_cache_db_fp is not None and db_fp != self._vector_cache_db_fp
        )
        if version_changed or fp_changed:
            self._clear_vector_cache_locked()
        if data_version is not None:
            self._vector_cache_data_version = data_version
        self._vector_cache_db_fp = db_fp

    def _cache_put_locked(
        self, key: tuple[str, int, str], entry: _CachedDocVectors
    ) -> None:
        existing = self._vector_cache.pop(key, None)
        if existing is not None:
            self._vector_cache_bytes -= existing.byte_size
        if (
            self._vector_cache_max_bytes <= 0
            or entry.byte_size > self._vector_cache_max_bytes
        ):
            return
        while (
            self._vector_cache
            and self._vector_cache_bytes + entry.byte_size
            > self._vector_cache_max_bytes
        ):
            _, evicted = self._vector_cache.popitem(last=False)
            self._vector_cache_bytes -= evicted.byte_size
        self._vector_cache[key] = entry
        self._vector_cache_bytes += entry.byte_size

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("PRAGMA journal_mode = WAL")
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS collections (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL UNIQUE,
                        description TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS documents (
                        id TEXT PRIMARY KEY,
                        collection_id TEXT REFERENCES collections(id) ON DELETE CASCADE,
                        session_id TEXT NOT NULL DEFAULT '',
                        filename TEXT NOT NULL,
                        file_type TEXT NOT NULL DEFAULT 'txt',
                        content_hash TEXT NOT NULL,
                        char_count INTEGER NOT NULL DEFAULT 0,
                        chunk_count INTEGER NOT NULL DEFAULT 0,
                        embedding_model TEXT NOT NULL DEFAULT '',
                        source_text TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_documents_collection
                        ON documents(collection_id);
                    CREATE INDEX IF NOT EXISTS idx_documents_hash
                        ON documents(content_hash);

                    CREATE TABLE IF NOT EXISTS chunks (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                        chunk_index INTEGER NOT NULL,
                        heading TEXT NOT NULL DEFAULT '',
                        text TEXT NOT NULL,
                        char_start INTEGER NOT NULL DEFAULT 0,
                        char_end INTEGER NOT NULL DEFAULT 0,
                        token_est INTEGER NOT NULL DEFAULT 1,
                        embedding BLOB,
                        embedding_dim INTEGER NOT NULL DEFAULT 0,
                        embedding_norm REAL NOT NULL DEFAULT 0.0,
                        embedding_model TEXT NOT NULL DEFAULT ''
                    );

                    CREATE INDEX IF NOT EXISTS idx_chunks_doc_id
                        ON chunks(doc_id, chunk_index);
                    CREATE INDEX IF NOT EXISTS idx_chunks_doc_embed
                        ON chunks(doc_id, embedding_dim, embedding_model);

                    CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                        text,
                        heading,
                        content='chunks',
                        content_rowid='id',
                        tokenize='porter unicode61'
                    );

                    CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
                        INSERT INTO chunks_fts(rowid, text, heading)
                        VALUES (new.id, new.text, new.heading);
                    END;

                    CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
                        INSERT INTO chunks_fts(chunks_fts, rowid, text, heading)
                        VALUES ('delete', old.id, old.text, old.heading);
                    END;

                    CREATE TRIGGER IF NOT EXISTS chunks_au AFTER UPDATE OF text, heading ON chunks BEGIN
                        INSERT INTO chunks_fts(chunks_fts, rowid, text, heading)
                        VALUES ('delete', old.id, old.text, old.heading);
                        INSERT INTO chunks_fts(rowid, text, heading)
                        VALUES (new.id, new.text, new.heading);
                    END;
                    """
                )
                doc_cols = {
                    row["name"]
                    for row in conn.execute("PRAGMA table_info(documents)").fetchall()
                }
                if "source_text" not in doc_cols:
                    conn.execute(
                        "ALTER TABLE documents ADD COLUMN source_text TEXT NOT NULL DEFAULT ''"
                    )
                chunk_cols = {
                    row["name"]
                    for row in conn.execute("PRAGMA table_info(chunks)").fetchall()
                }
                if "embedding_norm" not in chunk_cols:
                    conn.execute(
                        "ALTER TABLE chunks ADD COLUMN embedding_norm REAL NOT NULL DEFAULT 0.0"
                    )
                au_row = conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = 'chunks_au'"
                ).fetchone()
                au_sql = (
                    " ".join(str(au_row["sql"] or "").split()).lower() if au_row else ""
                )
                if "after update of text, heading on chunks" not in au_sql:
                    if not conn.in_transaction:
                        conn.execute("BEGIN IMMEDIATE")
                    try:
                        conn.execute("DROP TRIGGER IF EXISTS chunks_au")
                        conn.execute(
                            """
                            CREATE TRIGGER chunks_au AFTER UPDATE OF text, heading ON chunks BEGIN
                                INSERT INTO chunks_fts(chunks_fts, rowid, text, heading)
                                VALUES ('delete', old.id, old.text, old.heading);
                                INSERT INTO chunks_fts(rowid, text, heading)
                                VALUES (new.id, new.text, new.heading);
                            END
                            """
                        )
                    except Exception:
                        conn.rollback()
                        raise
                conn.execute(
                    """
                    UPDATE chunks
                    SET embedding_model = TRIM(COALESCE(embedding_model, ''))
                    WHERE embedding_model IS NULL
                       OR embedding_model != TRIM(embedding_model)
                    """
                )
                conn.execute(
                    """
                    UPDATE documents
                    SET embedding_model = TRIM(COALESCE(embedding_model, ''))
                    WHERE embedding_model IS NULL
                       OR embedding_model != TRIM(embedding_model)
                    """
                )
                conn.commit()
            finally:
                conn.close()

    # -------------------------------------------------------------- Collections
    def create_collection(self, name: str, description: str = "") -> dict[str, Any]:
        clean_name = re.sub(r"\s+", " ", (name or "").strip())
        if not clean_name:
            raise ValueError("Collection name cannot be empty.")
        if len(clean_name) > 80:
            raise ValueError("Collection name must be 80 characters or fewer.")
        clean_desc = (description or "").strip()[:300]
        now = time.time()
        col_id = f"col_{uuid.uuid4().hex[:12]}"

        with self._lock:
            conn = self._connect()
            try:
                existing = conn.execute(
                    "SELECT id, name, description, created_at, updated_at "
                    "FROM collections WHERE LOWER(name) = LOWER(?)",
                    (clean_name,),
                ).fetchone()
                if existing:
                    raise ValueError(
                        f"A collection named '{existing['name']}' already exists."
                    )
                conn.execute(
                    "INSERT INTO collections(id, name, description, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (col_id, clean_name, clean_desc, now, now),
                )
                conn.commit()
                return {
                    "id": col_id,
                    "name": clean_name,
                    "description": clean_desc,
                    "created_at": now,
                    "updated_at": now,
                    "file_count": 0,
                    "chunk_count": 0,
                    "documents": [],
                }
            finally:
                conn.close()

    def list_collections(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            cols = conn.execute(
                "SELECT id, name, description, created_at, updated_at "
                "FROM collections ORDER BY updated_at DESC, name ASC"
            ).fetchall()
            docs = conn.execute(
                "SELECT id, collection_id, filename, file_type, char_count, "
                "chunk_count, embedding_model, created_at, updated_at "
                "FROM documents WHERE collection_id IS NOT NULL "
                "ORDER BY created_at DESC"
            ).fetchall()

            docs_by_col: dict[str, list[dict[str, Any]]] = {}
            for d in docs:
                cid = d["collection_id"]
                docs_by_col.setdefault(cid, []).append(
                    {
                        "id": d["id"],
                        "collection_id": cid,
                        "filename": d["filename"],
                        "file_type": d["file_type"],
                        "char_count": int(d["char_count"] or 0),
                        "chunk_count": int(d["chunk_count"] or 0),
                        "embedding_model": d["embedding_model"] or "",
                        "created_at": d["created_at"],
                        "updated_at": d["updated_at"],
                    }
                )

            out: list[dict[str, Any]] = []
            for c in cols:
                cid = c["id"]
                c_docs = docs_by_col.get(cid, [])
                out.append(
                    {
                        "id": cid,
                        "name": c["name"],
                        "description": c["description"],
                        "created_at": c["created_at"],
                        "updated_at": c["updated_at"],
                        "file_count": len(c_docs),
                        "chunk_count": sum(d["chunk_count"] for d in c_docs),
                        "documents": c_docs,
                    }
                )
            return out
        finally:
            try:
                if conn.in_transaction:
                    conn.rollback()
            finally:
                conn.close()

    def get_collection(self, collection_id: str) -> dict[str, Any] | None:
        if not collection_id:
            return None
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            col = conn.execute(
                "SELECT id, name, description, created_at, updated_at "
                "FROM collections WHERE id = ?",
                (collection_id,),
            ).fetchone()
            if not col:
                return None
            cid = col["id"]
            docs = conn.execute(
                "SELECT id, collection_id, filename, file_type, char_count, "
                "chunk_count, embedding_model, created_at, updated_at "
                "FROM documents WHERE collection_id = ? "
                "ORDER BY created_at DESC",
                (cid,),
            ).fetchall()
            c_docs: list[dict[str, Any]] = [
                {
                    "id": d["id"],
                    "collection_id": cid,
                    "filename": d["filename"],
                    "file_type": d["file_type"],
                    "char_count": int(d["char_count"] or 0),
                    "chunk_count": int(d["chunk_count"] or 0),
                    "embedding_model": d["embedding_model"] or "",
                    "created_at": d["created_at"],
                    "updated_at": d["updated_at"],
                }
                for d in docs
            ]
            return {
                "id": cid,
                "name": col["name"],
                "description": col["description"],
                "created_at": col["created_at"],
                "updated_at": col["updated_at"],
                "file_count": len(c_docs),
                "chunk_count": sum(d["chunk_count"] for d in c_docs),
                "documents": c_docs,
            }
        finally:
            try:
                if conn.in_transaction:
                    conn.rollback()
            finally:
                conn.close()

    def rename_collection(self, collection_id: str, name: str) -> dict[str, Any]:
        col_id = (collection_id or "").strip()
        if not col_id:
            raise ValueError("Collection id cannot be empty.")
        clean_name = re.sub(r"\s+", " ", (name or "").strip())
        if not clean_name:
            raise ValueError("Collection name cannot be empty.")
        if len(clean_name) > 80:
            raise ValueError("Collection name must be 80 characters or fewer.")
        now = time.time()

        with self._lock:
            conn = self._connect()
            try:
                current = conn.execute(
                    "SELECT id, name, description, created_at, updated_at "
                    "FROM collections WHERE id = ?",
                    (col_id,),
                ).fetchone()
                if not current:
                    raise ValueError(f"Collection not found: {col_id}")
                conflict = conn.execute(
                    "SELECT id, name FROM collections "
                    "WHERE LOWER(name) = LOWER(?) AND id != ?",
                    (clean_name, col_id),
                ).fetchone()
                if conflict:
                    raise ValueError(
                        f"A collection named '{conflict['name']}' already exists."
                    )
                conn.execute(
                    "UPDATE collections SET name = ?, updated_at = ? WHERE id = ?",
                    (clean_name, now, col_id),
                )
                conn.commit()
            finally:
                conn.close()

        updated = self.get_collection(col_id)
        if updated is None:
            raise ValueError(f"Collection not found: {col_id}")
        return updated

    def delete_collection(self, collection_id: str) -> bool:
        if not collection_id:
            return False
        with self._lock:
            self._before_internal_write_locked()
            conn = self._connect()
            try:
                doc_rows = conn.execute(
                    "SELECT id FROM documents WHERE collection_id = ?",
                    (collection_id,),
                ).fetchall()
                deleted_doc_ids = [str(r["id"]) for r in doc_rows]
                cur = conn.execute(
                    "DELETE FROM collections WHERE id = ?", (collection_id,)
                )
                conn.commit()
                deleted = cur.rowcount > 0
                if deleted or deleted_doc_ids:
                    self._after_internal_write_locked(deleted_doc_ids)
                return deleted
            finally:
                conn.close()

    # --------------------------------------------------------------- Documents
    def index_document(
        self,
        filename: str,
        text: str,
        file_type: str = "txt",
        collection_id: str | None = None,
        session_id: str = "",
        embed_fn: EmbedFn | None = None,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        chunk_overlap: int = DEFAULT_CHUNK_OVERLAP,
        ephemeral: bool = False,
    ) -> dict[str, Any]:
        """Chunk and persist a document into SQLite (FTS5 + optional float32 vectors)."""
        norm_session_id = (session_id or "").strip()
        if ephemeral or ephemeral_policy.is_ephemeral_active(norm_session_id):
            raise PermissionError(
                "Cannot persist RAG index entries for ephemeral sessions."
            )
        clean_name = (
            os.path.basename((filename or "document.txt").strip()) or "document.txt"
        )
        clean_text = (text or "").strip()
        if not clean_text:
            raise ValueError(f"Document '{clean_name}' has no extractable text.")

        content_hash = hashlib.sha256(clean_text.encode("utf-8")).hexdigest()
        norm_col_id = (collection_id or "").strip() or None

        existing_meta: dict[str, Any] | None = None
        existing_chunk_count = 0
        chunks_complete = False
        existing_dim = 0

        with self._lock:
            conn = self._connect()
            try:
                if norm_col_id is not None:
                    row_col = conn.execute(
                        "SELECT id FROM collections WHERE id = ?", (norm_col_id,)
                    ).fetchone()
                    if not row_col:
                        raise ValueError(f"Collection not found: {norm_col_id}")
                    existing = conn.execute(
                        "SELECT id, filename, file_type, char_count, chunk_count, embedding_model "
                        "FROM documents WHERE collection_id = ? AND filename = ? AND content_hash = ?",
                        (norm_col_id, clean_name, content_hash),
                    ).fetchone()
                else:
                    existing = conn.execute(
                        "SELECT id, filename, file_type, char_count, chunk_count, embedding_model "
                        "FROM documents WHERE collection_id IS NULL AND filename = ? AND content_hash = ?",
                        (clean_name, content_hash),
                    ).fetchone()

                if existing:
                    existing_model = (existing["embedding_model"] or "").strip()
                    chunk_rows_db = conn.execute(
                        "SELECT id, LENGTH(embedding) AS embedding_bytes, "
                        "embedding_dim, embedding_model "
                        "FROM chunks WHERE doc_id = ? ORDER BY chunk_index ASC",
                        (existing["id"],),
                    ).fetchall()
                    existing_chunk_count = len(chunk_rows_db)
                    dims_seen: set[int] = set()
                    all_valid = bool(chunk_rows_db) and bool(existing_model)
                    for cr in chunk_rows_db:
                        c_bytes = int(cr["embedding_bytes"] or 0)
                        c_dim = int(cr["embedding_dim"] or 0)
                        c_model = (cr["embedding_model"] or "").strip()
                        if (
                            c_dim <= 0
                            or c_bytes != c_dim * 4
                            or c_model != existing_model
                        ):
                            all_valid = False
                        else:
                            dims_seen.add(c_dim)
                    if all_valid and len(dims_seen) == 1:
                        chunks_complete = True
                        existing_dim = next(iter(dims_seen))

                    existing_meta = {
                        "id": existing["id"],
                        "collection_id": norm_col_id,
                        "filename": existing["filename"],
                        "file_type": existing["file_type"],
                        "char_count": int(existing["char_count"] or 0),
                        "chunk_count": int(existing["chunk_count"] or 0),
                        "embedding_model": existing_model,
                        "retrieval_mode": "vector"
                        if (existing_model and chunks_complete)
                        else "fts5_bm25",
                        "deduplicated": True,
                    }
            finally:
                conn.close()

        if existing_meta is not None:
            if not callable(embed_fn) or existing_chunk_count == 0:
                return existing_meta

            existing_model = existing_meta["embedding_model"]
            # Fast-path dedup when embed_fn exposes its active model name without inference
            active_model = _resolve_active_embed_model(embed_fn)
            if chunks_complete and active_model is not None:
                if active_model == existing_model:
                    return existing_meta

            # Compute backfill embeddings outside self._lock so concurrent reads stay responsive
            backfill_chunks: list[tuple[int, str]] = []
            backfill_vectors: list[list[float]] | None = None
            backfill_model = ""
            try:
                batch_embed_fn = _prepare_batch_embed_fn(embed_fn)
                if batch_embed_fn is None:
                    return existing_meta

                if chunks_complete:
                    batch_active_model = _resolve_active_embed_model(batch_embed_fn)
                    if batch_active_model is not None:
                        if batch_active_model == existing_model:
                            return existing_meta
                        active_model = batch_active_model

                with self._lock:
                    conn = self._connect()
                    try:
                        text_rows_db = conn.execute(
                            "SELECT id, text FROM chunks WHERE doc_id = ? ORDER BY chunk_index ASC",
                            (existing_meta["id"],),
                        ).fetchall()
                    finally:
                        conn.close()
                if not text_rows_db:
                    return existing_meta

                backfill_chunks = [
                    (int(tr["id"]), str(tr["text"])) for tr in text_rows_db
                ]
                chunk_texts = [c[1] for c in backfill_chunks]
                if chunks_complete and active_model is None:
                    # Probe the first chunk to detect whether the active model/dimension changed
                    probe_vecs, probe_model = batch_embed_fn([chunk_texts[0]])
                    probe_model_clean = (probe_model or "").strip()
                    if (
                        probe_vecs is None
                        or not isinstance(probe_vecs, list)
                        or len(probe_vecs) != 1
                        or not probe_vecs[0]
                        or not probe_model_clean
                    ):
                        return existing_meta
                    if (
                        probe_model_clean == existing_model
                        and len(probe_vecs[0]) == existing_dim
                    ):
                        return existing_meta
                    if len(chunk_texts) == 1:
                        backfill_vectors = probe_vecs
                        backfill_model = probe_model_clean
                    else:
                        rest_vecs, rest_model = _compute_embeddings_in_batches(
                            chunk_texts[1:], batch_embed_fn
                        )
                        if rest_vecs is not None:
                            backfill_vectors = [probe_vecs[0]] + rest_vecs
                            backfill_model = rest_model or probe_model_clean
                else:
                    backfill_vectors, backfill_model = _compute_embeddings_in_batches(
                        chunk_texts, batch_embed_fn
                    )
            except Exception:
                _log.debug(
                    "local_rag.index_document: embedding backfill failed, preserving existing document",
                    exc_info=True,
                )
                return existing_meta

            backfill_model = str(backfill_model or "").strip()
            if (
                backfill_vectors is None
                or len(backfill_vectors) != len(backfill_chunks)
                or not backfill_model
            ):
                return existing_meta

            update_rows: list[tuple[bytes, int, float, str, int]] = []
            for (cid, _txt), vec in zip(backfill_chunks, backfill_vectors, strict=True):
                if not vec:
                    return existing_meta
                norm = _vector_norm(vec)
                if norm <= 0.0:
                    return existing_meta
                update_rows.append(
                    (_pack_vector(vec), len(vec), norm, backfill_model, cid)
                )

            now = time.time()
            with self._lock:
                self._before_internal_write_locked()
                conn = self._connect()
                try:
                    cur = conn.execute(
                        "UPDATE documents SET embedding_model = ?, updated_at = ? WHERE id = ?",
                        (backfill_model, now, existing_meta["id"]),
                    )
                    if cur.rowcount == 0:
                        return existing_meta
                    conn.executemany(
                        """
                        UPDATE chunks
                        SET embedding = ?, embedding_dim = ?, embedding_norm = ?, embedding_model = ?
                        WHERE id = ?
                        """,
                        update_rows,
                    )
                    if norm_col_id is not None:
                        conn.execute(
                            "UPDATE collections SET updated_at = ? WHERE id = ?",
                            (now, norm_col_id),
                        )
                    conn.commit()
                    self._after_internal_write_locked([existing_meta["id"]])
                finally:
                    conn.close()

            return {
                "id": existing_meta["id"],
                "collection_id": norm_col_id,
                "filename": existing_meta["filename"],
                "file_type": existing_meta["file_type"],
                "char_count": existing_meta["char_count"],
                "chunk_count": existing_meta["chunk_count"],
                "embedding_model": backfill_model,
                "retrieval_mode": "vector",
                "deduplicated": False,
                "backfilled": True,
            }

        drafts = chunk_document_text(
            clean_text, chunk_size=chunk_size, chunk_overlap=chunk_overlap
        )
        if not drafts:
            raise ValueError(f"Could not create text chunks for '{clean_name}'.")

        # Compute embeddings outside the SQLite write lock so concurrent reads stay responsive
        vectors: list[list[float]] | None = None
        embed_model_used = ""
        if callable(embed_fn):
            try:
                batch_embed_fn = _prepare_batch_embed_fn(embed_fn)
                if batch_embed_fn is not None:
                    vectors, embed_model_used = _compute_embeddings_in_batches(
                        [d.text for d in drafts], batch_embed_fn
                    )
            except Exception:
                _log.debug(
                    "local_rag.index_document: embedding failed, falling back to FTS5 BM25",
                    exc_info=True,
                )
                vectors = None
                embed_model_used = ""

        embed_model_used = str(embed_model_used or "").strip()
        doc_id = f"doc_{uuid.uuid4().hex[:12]}"
        now = time.time()

        with self._lock:
            self._before_internal_write_locked()
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO documents(
                        id, collection_id, session_id, filename, file_type,
                        content_hash, char_count, chunk_count, embedding_model,
                        source_text, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        doc_id,
                        norm_col_id,
                        norm_session_id,
                        clean_name,
                        (file_type or "txt").lower().lstrip("."),
                        content_hash,
                        len(clean_text),
                        len(drafts),
                        embed_model_used,
                        clean_text,
                        now,
                        now,
                    ),
                )
                chunk_rows = []
                for idx, draft in enumerate(drafts):
                    emb_blob: bytes | None = None
                    emb_dim = 0
                    emb_norm = 0.0
                    if vectors is not None:
                        vec = vectors[idx]
                        if vec:
                            emb_blob = _pack_vector(vec)
                            emb_dim = len(vec)
                            emb_norm = _vector_norm(vec)
                    chunk_rows.append(
                        (
                            doc_id,
                            draft.chunk_index,
                            draft.heading,
                            draft.text,
                            draft.char_start,
                            draft.char_end,
                            draft.token_est,
                            emb_blob,
                            emb_dim,
                            emb_norm,
                            embed_model_used if emb_blob is not None else "",
                        )
                    )
                conn.executemany(
                    """
                    INSERT INTO chunks(
                        doc_id, chunk_index, heading, text,
                        char_start, char_end, token_est,
                        embedding, embedding_dim, embedding_norm, embedding_model
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    chunk_rows,
                )
                if norm_col_id is not None:
                    conn.execute(
                        "UPDATE collections SET updated_at = ? WHERE id = ?",
                        (now, norm_col_id),
                    )
                conn.commit()
                self._after_internal_write_locked([doc_id])
            finally:
                conn.close()

        return {
            "id": doc_id,
            "collection_id": norm_col_id,
            "filename": clean_name,
            "file_type": (file_type or "txt").lower().lstrip("."),
            "char_count": len(clean_text),
            "chunk_count": len(drafts),
            "embedding_model": embed_model_used,
            "retrieval_mode": "vector" if embed_model_used else "fts5_bm25",
            "deduplicated": False,
        }

    def get_document(self, doc_id: str) -> dict[str, Any] | None:
        if not doc_id:
            return None
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            row = conn.execute(
                "SELECT id, collection_id, filename, file_type, char_count, "
                "chunk_count, embedding_model, created_at, updated_at "
                "FROM documents WHERE id = ?",
                (doc_id,),
            ).fetchone()
            if not row:
                return None
            return dict(row)
        finally:
            try:
                if conn.in_transaction:
                    conn.rollback()
            finally:
                conn.close()

    def delete_document(self, doc_id: str) -> bool:
        if not doc_id:
            return False
        with self._lock:
            self._before_internal_write_locked()
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT collection_id FROM documents WHERE id = ?", (doc_id,)
                ).fetchone()
                cur = conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
                if row and row["collection_id"]:
                    conn.execute(
                        "UPDATE collections SET updated_at = ? WHERE id = ?",
                        (time.time(), row["collection_id"]),
                    )
                conn.commit()
                deleted = cur.rowcount > 0
                if deleted:
                    self._after_internal_write_locked([doc_id])
                return deleted
            finally:
                conn.close()

    @staticmethod
    def _fetch_reindex_doc_page(
        conn: sqlite3.Connection,
        norm_col_id: str | None,
        rechunk_requested: bool,
        cursor: tuple[float, str] | None,
        page_size: int = _REINDEX_DOC_PAGE_SIZE,
    ) -> list[sqlite3.Row]:
        col = "source_text" if rechunk_requested else "'' AS source_text"
        where: list[str] = ["collection_id = ?"] if norm_col_id is not None else []
        params: list[Any] = [norm_col_id] if norm_col_id is not None else []
        if cursor is not None:
            where.append("(created_at > ? OR (created_at = ? AND id > ?))")
            params.extend((cursor[0], cursor[0], cursor[1]))
        w = f"WHERE {' AND '.join(where)} " if where else ""
        sql = f"SELECT id, collection_id, created_at, {col} FROM documents {w}ORDER BY created_at ASC, id ASC LIMIT ?"
        return conn.execute(sql, [*params, page_size]).fetchall()

    def _commit_reindex_batch(
        self, conn: sqlite3.Connection, ready_docs: Sequence[_PendingReindexDoc]
    ) -> tuple[int, int, int, str, bool]:
        prepared: list[tuple[_PendingReindexDoc, list[tuple[Any, ...]], int]] = []
        for doc in ready_docs:
            mdl = doc.embed_model_used
            if doc.mode == "rechunk":
                crows: list[tuple[Any, ...]] = []
                emb_n = 0
                for idx, d in enumerate(doc.items):
                    vec = None if doc.failed else doc.vectors[idx]
                    n = _vector_norm(vec) if vec else 0.0
                    blob = _pack_vector(vec) if vec and n > 0.0 else None
                    ok = vec is not None and blob is not None
                    emb_n += int(ok)
                    dim, nv, em = (len(vec), n, mdl) if ok and vec else (0, 0.0, "")
                    r1 = (doc.doc_id, d.chunk_index, d.heading, d.text, d.char_start)
                    crows.append((*r1, d.char_end, d.token_est, blob, dim, nv, em))
                prepared.append((doc, crows, emb_n))
            elif not doc.failed and mdl:
                urows: list[tuple[Any, ...]] = []
                for cid, vec in zip(doc.items, doc.vectors, strict=True):
                    n = _vector_norm(vec) if vec else 0.0
                    if not vec or n <= 0.0:
                        urows.clear()
                        break
                    urows.append((_pack_vector(vec), len(vec), n, mdl, cid))
                if urows:
                    prepared.append((doc, urows, len(urows)))
        if not prepared:
            return 0, 0, 0, "", False
        now, rc, tc, re_c, last_model = time.time(), 0, 0, 0, ""
        committed: list[str] = []
        cols: set[str] = set()
        ins_sql = "INSERT INTO chunks(doc_id, chunk_index, heading, text, char_start, char_end, token_est, embedding, embedding_dim, embedding_norm, embedding_model) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        u_doc = "UPDATE documents SET chunk_count = ?, embedding_model = ?, updated_at = ? WHERE id = ?"
        u_emb = "UPDATE documents SET embedding_model = ?, updated_at = ? WHERE id = ?"
        u_chk = "UPDATE chunks SET embedding = ?, embedding_dim = ?, embedding_norm = ?, embedding_model = ? WHERE id = ?"
        u_col = "UPDATE collections SET updated_at = ? WHERE id = ?"
        q_sel = "SELECT 1 FROM documents WHERE id = ?"
        with self._lock:
            self._before_internal_write_locked()
            try:
                for doc, rows, emb_n in prepared:
                    did, mdl = doc.doc_id, doc.embed_model_used
                    if doc.mode == "rechunk":
                        if not conn.execute(q_sel, (did,)).fetchone():
                            continue
                        conn.execute("DELETE FROM chunks WHERE doc_id = ?", (did,))
                        conn.executemany(ins_sql, rows)
                        em = mdl if emb_n == len(doc.items) else ""
                        conn.execute(u_doc, (len(doc.items), em, now, did))
                        rc, tc = rc + 1, tc + len(doc.items)
                        last_model = mdl if mdl and emb_n > 0 else last_model
                    else:
                        if conn.execute(u_emb, (mdl, now, did)).rowcount == 0:
                            continue
                        conn.executemany(u_chk, rows)
                        last_model = mdl
                    committed.append(did)
                    if doc.collection_id:
                        cols.add(doc.collection_id)
                    re_c += emb_n
                if not committed:
                    if conn.in_transaction:
                        conn.rollback()
                    return 0, 0, 0, "", False
                if cols:
                    conn.executemany(u_col, [(now, c) for c in cols])
                conn.commit()
                self._after_internal_write_locked(committed)
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
        return rc, tc, re_c, last_model, True

    def reindex(
        self,
        embed_fn: EmbedFn | None = None,
        chunk_size: int | None = None,
        chunk_overlap: int | None = None,
        collection_id: str | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Re-embed stored chunks and re-chunk source_text in streamed batches."""
        rechunk_req = chunk_size is not None
        r_size, r_overlap = int(chunk_size or 0), int(chunk_overlap or 0)
        if rechunk_req and r_size < 1:
            raise ValueError("chunk_size must be a positive integer.")
        if rechunk_req and not (0 <= r_overlap < r_size):
            raise ValueError("chunk_overlap must be >= 0 and less than chunk_size.")
        norm_col = (collection_id or "").strip() or None
        b_embed = _prepare_batch_embed_fn(embed_fn) if callable(embed_fn) else None
        bsz, psz = _REINDEX_EMBED_BATCH_SIZE, _REINDEX_DOC_PAGE_SIZE
        stats = {
            "documents_processed": 0,
            "documents_rechunked": 0,
            "chunks_reembedded": 0,
            "total_chunks": 0,
        }
        last_model = ""
        embed_q: deque[tuple[_PendingReindexDoc, int, str]] = deque()
        ready_q: list[_PendingReindexDoc] = []
        conn = self._connect()
        P = _PendingReindexDoc

        def _try_embed(txts: list[str]) -> tuple[list[list[float]] | None, str]:
            assert b_embed is not None
            try:
                v, m = _compute_embeddings_in_batches(txts, b_embed, batch_size=bsz)
                return v, (m or "").strip()
            except Exception:
                _log.debug("local_rag.reindex: embedding call failed", exc_info=True)
                return None, ""

        def _flush() -> None:
            nonlocal last_model
            if not ready_q:
                return
            batch, ready_q[:] = list(ready_q), []
            stats["documents_processed"] += len(batch)
            rc, tc, re_c, mdl, ok = self._commit_reindex_batch(conn, batch)
            stats["documents_rechunked"] += rc
            stats["total_chunks"] += tc
            stats["chunks_reembedded"] += re_c
            last_model = mdl or last_model
            if ok and progress_callback is not None:
                try:
                    progress_callback(dict(stats))
                except Exception:
                    _log.debug("local_rag.reindex: callback failed", exc_info=True)

        def _drain(*, flush_all: bool) -> None:
            nonlocal embed_q
            while b_embed and embed_q and (flush_all or len(embed_q) >= bsz):
                sl = [embed_q.popleft() for _ in range(min(len(embed_q), bsz))]
                vecs, mdl = _try_embed([it[2] for it in sl])
                ready: list[_PendingReindexDoc] = []
                if vecs is not None and len(vecs) == len(sl):
                    for (pd, cidx, _), vec in zip(sl, vecs, strict=True):
                        pd.vectors[cidx] = vec
                        pd.embedded_count += 1
                        pd.embed_model_used = mdl or pd.embed_model_used
                        if pd.embedded_count == len(pd.texts):
                            ready.append(pd)
                else:
                    aff = list({p.doc_id: p for p, _, _ in sl}.values())
                    seen = {p.doc_id for p in aff}
                    embed_q = deque(it for it in embed_q if it[0].doc_id not in seen)
                    for pd in aff:
                        dv, dm = _try_embed(pd.texts)
                        ok = dv is not None and len(dv) == len(pd.texts)
                        pd.vectors = list(dv) if ok and dv else [None] * len(pd.texts)
                        pd.embed_model_used = dm if ok else ""
                        pd.failed, pd.embedded_count = not ok, len(pd.texts)
                        ready.append(pd)
                ready_q.extend(ready)
                _flush()

        try:
            cursor: tuple[float, str] | None = None
            while True:
                with self._lock:
                    page = self._fetch_reindex_doc_page(
                        conn, norm_col, rechunk_req, cursor
                    )
                    if not page:
                        break
                    cursor = (float(page[-1]["created_at"]), str(page[-1]["id"]))
                    re_ids = [
                        str(r["id"])
                        for r in page
                        if not (rechunk_req and str(r["source_text"] or "").strip())
                    ]
                    by_doc: dict[str, list[tuple[int, str]]] = {d: [] for d in re_ids}
                    if re_ids:
                        ph = ",".join("?" for _ in re_ids)
                        q = f"SELECT id, doc_id, text FROM chunks WHERE doc_id IN ({ph}) ORDER BY doc_id ASC, chunk_index ASC"
                        for r in conn.execute(q, re_ids).fetchall():
                            by_doc[r["doc_id"]].append((int(r["id"]), str(r["text"])))
                for drow in page:
                    did, src = str(drow["id"]), str(drow["source_text"] or "").strip()
                    col = str(drow["collection_id"] or "").strip() or None
                    pdoc: _PendingReindexDoc | None = None
                    if rechunk_req and src:
                        dr = chunk_document_text(src, r_size, r_overlap)
                        if dr:
                            ts = [str(d.text) for d in dr]
                            pdoc = P(did, col, "rechunk", ts, dr, [None] * len(ts))
                        else:
                            stats["documents_processed"] += 1
                    else:
                        cp = by_doc.get(did, [])
                        stats["total_chunks"] += len(cp)
                        if cp and b_embed is not None:
                            ts, ids = [t for _, t in cp], [c for c, _ in cp]
                            pdoc = P(did, col, "reembed", ts, ids, [None] * len(ts))
                        else:
                            stats["documents_processed"] += 1
                    if pdoc is None:
                        continue
                    if b_embed is None:
                        ready_q.append(pdoc)
                        if len(ready_q) >= psz:
                            _flush()
                    else:
                        embed_q.extend((pdoc, i, t) for i, t in enumerate(pdoc.texts))
                        _drain(flush_all=False)
                if len(page) < psz:
                    break
            _drain(flush_all=True)
            _flush()
        finally:
            conn.close()
        mode = "vector" if last_model else "fts5_bm25"
        return {**stats, "embedding_model": last_model, "retrieval_mode": mode}

    # --------------------------------------------------------------- Retrieval
    def retrieve(
        self,
        query: str,
        doc_ids: Sequence[str] | None = None,
        collection_ids: Sequence[str] | None = None,
        top_k: int = DEFAULT_TOP_K,
        embed_fn: EmbedFn | None = None,
        search_mode: str = "hybrid",
    ) -> dict[str, Any]:
        """Retrieve top-K passages scoped to doc_ids and/or collection_ids.

        Uses cosine similarity over stored float32 vectors when an embedding
        model is configured and chunks have embeddings; automatically falls
        back to SQLite FTS5 BM25 scoring otherwise.
        """
        clean_doc_ids = [str(d).strip() for d in (doc_ids or []) if str(d).strip()]
        clean_col_ids = [
            str(c).strip() for c in (collection_ids or []) if str(c).strip()
        ]
        if not clean_doc_ids and not clean_col_ids:
            return {
                "passages": [],
                "retrieval_mode": "fts5_bm25",
                "embedding_model": "",
            }

        top_k = max(1, min(int(top_k or DEFAULT_TOP_K), 20))
        scope_clauses: list[str] = []
        scope_params: list[Any] = []
        if clean_doc_ids:
            ph = ",".join("?" for _ in clean_doc_ids)
            scope_clauses.append(f"d.id IN ({ph})")
            scope_params.extend(clean_doc_ids)
        if clean_col_ids:
            ph = ",".join("?" for _ in clean_col_ids)
            scope_clauses.append(f"d.collection_id IN ({ph})")
            scope_params.extend(clean_col_ids)
        scope_sql = " OR ".join(scope_clauses)

        query_str = (query or "").strip()
        norm_search_mode = (search_mode or "hybrid").strip().lower()
        keyword_only = norm_search_mode in ("keyword", "fts5", "fts5_bm25", "bm25")
        effective_embed_fn = None if keyword_only else embed_fn
        fts_expr, tokens = _build_safe_fts5_query(query)
        passages: list[dict[str, Any]] = []

        conn: sqlite3.Connection | None = None
        try:
            # 1. Gate embedding existence check on callable(effective_embed_fn) and non-empty query
            active_model = (
                _resolve_active_embed_model(effective_embed_fn)
                if (callable(effective_embed_fn) and query_str)
                else None
            )
            has_embeddings = False
            conn = self._connect()
            conn.execute("BEGIN")
            if callable(effective_embed_fn) and query_str:
                if active_model:
                    exists_row = conn.execute(
                        f"""
                        SELECT 1
                        FROM chunks c
                        JOIN documents d ON d.id = c.doc_id
                        WHERE ({scope_sql})
                          AND c.embedding_dim > 0
                          AND c.embedding_model = ?
                        LIMIT 1
                        """,
                        scope_params + [active_model],
                    ).fetchone()
                else:
                    exists_row = conn.execute(
                        f"""
                        SELECT 1
                        FROM chunks c
                        JOIN documents d ON d.id = c.doc_id
                        WHERE ({scope_sql})
                          AND c.embedding_dim > 0
                        LIMIT 1
                        """,
                        scope_params,
                    ).fetchone()
                has_embeddings = exists_row is not None

            # 2. Vector similarity path if embeddings exist and query embedding succeeds
            query_vec: list[float] | None = None
            query_embed_model = ""
            if has_embeddings and callable(effective_embed_fn):
                try:
                    vecs, model_used = effective_embed_fn([query_str])
                    if vecs and isinstance(vecs, list) and len(vecs) == 1 and vecs[0]:
                        query_embed_model = str(model_used or "").strip()
                        if query_embed_model:
                            query_vec = [float(x) for x in vecs[0]]
                except Exception:
                    _log.debug(
                        "local_rag.retrieve: query embedding failed, falling back to FTS5 BM25",
                        exc_info=True,
                    )
                    query_vec = None
                    query_embed_model = ""

            np_mod = _np
            q_unit = (
                _prepare_query_unit_vector(query_vec, np_mod=np_mod)
                if query_vec is not None
                else None
            )

            # 3. Reuse the single SQLite connection for vector scoring, hydration, and FTS5 fallback
            assert conn is not None
            if query_vec is not None and q_unit is not None and query_embed_model:
                q_dim = len(query_vec)
                expected_bytes = q_dim * 4
                np_dtype = np_mod.dtype("<f4") if np_mod is not None else None

                # Detect whether any chunk in scope lacks a valid embedding matching q_dim and query_embed_model
                uncovered_row = conn.execute(
                    f"""
                    SELECT 1
                    FROM chunks c
                    JOIN documents d ON d.id = c.doc_id
                    WHERE ({scope_sql})
                      AND (
                          c.embedding_dim != ?
                          OR c.embedding_model != ?
                      )
                    LIMIT 1
                    """,
                    scope_params + [q_dim, query_embed_model],
                ).fetchone()
                has_uncovered_chunks = uncovered_row is not None
                rrf_pool_k = max(top_k * 3, 20)

                # Optional small FTS5 lexical boost for homogeneous vector scope
                fts_boost: dict[int, float] = {}
                if not has_uncovered_chunks and fts_expr:
                    try:
                        bm_rows = conn.execute(
                            f"""
                            SELECT c.id, bm25(chunks_fts) AS rank
                            FROM chunks_fts
                            JOIN chunks c ON c.id = chunks_fts.rowid
                            JOIN documents d ON d.id = c.doc_id
                            WHERE chunks_fts MATCH ? AND ({scope_sql})
                            ORDER BY rank ASC
                            LIMIT ?
                            """,
                            [fts_expr] + scope_params + [top_k * 3],
                        ).fetchall()
                        for r in bm_rows:
                            raw_rank = abs(float(r["rank"] or 0.0))
                            fts_boost[int(r["id"])] = 0.08 * (
                                raw_rank / (1.0 + raw_rank)
                            )
                    except sqlite3.OperationalError:
                        _log.debug(
                            "local_rag.retrieve: FTS5 boost query skipped",
                            exc_info=True,
                        )

                # Verify external SQLite writes via PRAGMA data_version and DB/WAL fingerprint
                dv_row = conn.execute("PRAGMA data_version").fetchone()
                data_version = int(dv_row[0]) if dv_row is not None else None
                db_fp = self._db_write_fingerprint()
                scoped_doc_ids = [
                    str(r[0])
                    for r in conn.execute(
                        f"SELECT DISTINCT d.id FROM documents d WHERE ({scope_sql}) ORDER BY d.id ASC",
                        scope_params,
                    ).fetchall()
                ]

                use_vec_np = _is_vectorized_numpy(np_mod)
                cached_hits: dict[str, _CachedDocVectors] = {}
                missing_doc_ids: list[str] = []
                with self._cache_lock:
                    self._sync_external_writes_locked(data_version, db_fp)
                    cache_gen = self._cache_generation
                    for did in scoped_doc_ids:
                        cache_key = (did, q_dim, query_embed_model)
                        entry = self._vector_cache.get(cache_key)
                        if entry is not None:
                            if (
                                not use_vec_np
                                and entry.chunk_ids
                                and not entry.unit_arrays
                            ):
                                missing_doc_ids.append(did)
                                continue
                            self._vector_cache.move_to_end(cache_key)
                            cached_hits[did] = entry
                        else:
                            missing_doc_ids.append(did)

                if any(entry.has_invalid_blobs for entry in cached_hits.values()):
                    has_uncovered_chunks = True

                # Stream minimal vector rows on cache misses and keep top candidates in a bounded min-heap
                heap_limit = rrf_pool_k if has_uncovered_chunks else top_k
                top_heap: list[tuple[float, int, int, int]] = []
                first_chunk_embed_model = ""
                seq = 0
                fts_get = fts_boost.get
                heappush = heapq.heappush
                heapreplace = heapq.heapreplace
                isfinite = math.isfinite
                dot_fn = _dot_product

                # Load and score cache-miss documents in batched queries using idx_chunks_doc_embed
                newly_built: dict[tuple[str, int, str], _CachedDocVectors] = {}
                if missing_doc_ids:
                    doc_cids: dict[str, list[int]] = {d: [] for d in missing_doc_ids}
                    doc_cidxs: dict[str, list[int]] = {d: [] for d in missing_doc_ids}
                    doc_units: dict[str, list[Any]] = {d: [] for d in missing_doc_ids}
                    doc_invalid: dict[str, bool] = {d: False for d in missing_doc_ids}

                    cur = conn.cursor()
                    cur.row_factory = None
                    try:
                        for batch_start in range(
                            0, len(missing_doc_ids), _DOC_ID_BATCH_SIZE
                        ):
                            batch_dids = missing_doc_ids[
                                batch_start : batch_start + _DOC_ID_BATCH_SIZE
                            ]
                            d_ph = ",".join("?" for _ in batch_dids)
                            cur.execute(
                                f"""
                                SELECT c.doc_id, c.id, c.chunk_index, c.embedding, c.embedding_norm
                                FROM chunks c
                                WHERE c.doc_id IN ({d_ph})
                                  AND c.embedding_dim = ?
                                  AND c.embedding_model = ?
                                ORDER BY c.doc_id ASC, c.id ASC
                                """,
                                batch_dids + [q_dim, query_embed_model],
                            )
                            while True:
                                batch = cur.fetchmany(_VECTOR_BATCH_SIZE)
                                if not batch:
                                    break
                                for (
                                    row_doc_id,
                                    chunk_id,
                                    chunk_index,
                                    blob,
                                    stored_norm,
                                ) in batch:
                                    if not first_chunk_embed_model:
                                        first_chunk_embed_model = query_embed_model
                                    cos = _score_vector_blob(
                                        blob,
                                        expected_bytes,
                                        stored_norm,
                                        q_unit,
                                        np_mod=np_mod,
                                        np_dtype=np_dtype,
                                    )
                                    if cos is None:
                                        has_uncovered_chunks = True
                                        doc_invalid[str(row_doc_id)] = True
                                        continue
                                    cid = int(chunk_id)
                                    cidx = int(chunk_index)
                                    did_str = str(row_doc_id)
                                    if use_vec_np:
                                        unit_row = _build_unit_numpy_row(
                                            blob,
                                            expected_bytes,
                                            stored_norm,
                                            np_mod,
                                            np_dtype,
                                        )
                                        if unit_row is not None:
                                            doc_cids[did_str].append(cid)
                                            doc_cidxs[did_str].append(cidx)
                                            doc_units[did_str].append(unit_row)
                                        else:
                                            has_uncovered_chunks = True
                                            doc_invalid[did_str] = True
                                            continue
                                    else:
                                        unit_arr = _build_unit_vector_array(
                                            blob, expected_bytes, stored_norm
                                        )
                                        if unit_arr is not None:
                                            doc_cids[did_str].append(cid)
                                            doc_cidxs[did_str].append(cidx)
                                            doc_units[did_str].append(unit_arr)
                                        else:
                                            has_uncovered_chunks = True
                                            doc_invalid[did_str] = True
                                            continue
                                    # Map cosine [-1, 1] -> [0, 1] and add modest lexical boost
                                    norm_score = max(
                                        0.0,
                                        min(
                                            1.0,
                                            (cos + 1.0) / 2.0 + fts_get(cid, 0.0),
                                        ),
                                    )
                                    entry_item = (norm_score, -cidx, -seq, cid)
                                    seq += 1
                                    if len(top_heap) < heap_limit:
                                        heappush(top_heap, entry_item)
                                    elif entry_item > top_heap[0]:
                                        heapreplace(top_heap, entry_item)
                    finally:
                        cur.close()

                    for did in missing_doc_ids:
                        cids_t = tuple(doc_cids[did])
                        cidxs_t = tuple(doc_cidxs[did])
                        units_list = doc_units[did]
                        n_vecs = len(cids_t)
                        byte_sz = n_vecs * expected_bytes
                        if use_vec_np and n_vecs > 0:
                            mat = np_mod.empty((n_vecs, q_dim), dtype=np_mod.float32)
                            for i_row, u_row in enumerate(units_list):
                                mat[i_row] = u_row
                            built = _CachedDocVectors(
                                chunk_ids=cids_t,
                                chunk_indices=cidxs_t,
                                unit_arrays=(),
                                np_matrix=mat,
                                has_invalid_blobs=doc_invalid[did],
                                byte_size=byte_sz,
                            )
                        else:
                            built = _CachedDocVectors(
                                chunk_ids=cids_t,
                                chunk_indices=cidxs_t,
                                unit_arrays=tuple(units_list),
                                np_matrix=None,
                                has_invalid_blobs=doc_invalid[did],
                                byte_size=byte_sz,
                            )
                        newly_built[(did, q_dim, query_embed_model)] = built

                    if newly_built:
                        with self._cache_lock:
                            if self._cache_generation == cache_gen:
                                for c_key, c_entry in newly_built.items():
                                    self._cache_put_locked(c_key, c_entry)

                # Score warm cache hits without touching SQLite BLOBs
                upgraded_entries: dict[tuple[str, int, str], _CachedDocVectors] = {}
                for did in scoped_doc_ids:
                    entry = cached_hits.get(did)
                    if entry is None or not entry.chunk_ids:
                        continue
                    if not first_chunk_embed_model:
                        first_chunk_embed_model = query_embed_model
                    cids_t = entry.chunk_ids
                    cidxs_t = entry.chunk_indices
                    if use_vec_np:
                        mat = entry.np_matrix
                        if mat is None:
                            mat = _build_numpy_matrix_from_arrays(
                                entry.unit_arrays, q_dim, np_mod
                            )
                            upgraded_entries[(did, q_dim, query_embed_model)] = (
                                _CachedDocVectors(
                                    chunk_ids=cids_t,
                                    chunk_indices=cidxs_t,
                                    unit_arrays=entry.unit_arrays,
                                    np_matrix=mat,
                                    has_invalid_blobs=entry.has_invalid_blobs,
                                    byte_size=entry.byte_size,
                                )
                            )
                        scores_np = np_mod.matmul(mat, q_unit)
                        scores_list = (
                            scores_np.tolist()
                            if hasattr(scores_np, "tolist")
                            else list(scores_np)
                        )
                        for cid, cidx, raw_cos in zip(
                            cids_t, cidxs_t, scores_list, strict=False
                        ):
                            cos = float(raw_cos)
                            if not isfinite(cos):
                                has_uncovered_chunks = True
                                continue
                            norm_score = (cos + 1.0) * 0.5 + fts_get(cid, 0.0)
                            if norm_score < 0.0:
                                norm_score = 0.0
                            elif norm_score > 1.0:
                                norm_score = 1.0
                            entry_item = (norm_score, -cidx, -seq, cid)
                            seq += 1
                            if len(top_heap) < heap_limit:
                                heappush(top_heap, entry_item)
                            elif entry_item > top_heap[0]:
                                heapreplace(top_heap, entry_item)
                    elif np_mod is not None:
                        np_dot = np_mod.dot
                        for cid, cidx, unit_vec in zip(
                            cids_t, cidxs_t, entry.unit_arrays, strict=False
                        ):
                            cos = float(np_dot(q_unit, unit_vec))
                            if not isfinite(cos):
                                has_uncovered_chunks = True
                                continue
                            norm_score = (cos + 1.0) * 0.5 + fts_get(cid, 0.0)
                            if norm_score < 0.0:
                                norm_score = 0.0
                            elif norm_score > 1.0:
                                norm_score = 1.0
                            entry_item = (norm_score, -cidx, -seq, cid)
                            seq += 1
                            if len(top_heap) < heap_limit:
                                heappush(top_heap, entry_item)
                            elif entry_item > top_heap[0]:
                                heapreplace(top_heap, entry_item)
                    else:
                        for cid, cidx, unit_vec in zip(
                            cids_t, cidxs_t, entry.unit_arrays, strict=False
                        ):
                            cos = float(dot_fn(q_unit, unit_vec))
                            if not isfinite(cos):
                                has_uncovered_chunks = True
                                continue
                            norm_score = (cos + 1.0) * 0.5 + fts_get(cid, 0.0)
                            if norm_score < 0.0:
                                norm_score = 0.0
                            elif norm_score > 1.0:
                                norm_score = 1.0
                            entry_item = (norm_score, -cidx, -seq, cid)
                            seq += 1
                            if len(top_heap) < heap_limit:
                                heappush(top_heap, entry_item)
                            elif entry_item > top_heap[0]:
                                heapreplace(top_heap, entry_item)

                if upgraded_entries:
                    with self._cache_lock:
                        if self._cache_generation == cache_gen:
                            for c_key, c_entry in upgraded_entries.items():
                                self._cache_put_locked(c_key, c_entry)

                if top_heap:
                    top_candidates = sorted(
                        top_heap, key=lambda item: (-item[0], -item[1], -item[2])
                    )

                    if not has_uncovered_chunks:
                        # Homogeneous vector scope: keep existing vector path verbatim
                        top_ids = [item[3] for item in top_candidates]
                        id_ph = ",".join("?" for _ in top_ids)
                        hydrated_rows = conn.execute(
                            f"""
                            SELECT c.id, c.doc_id, c.chunk_index, c.heading, c.text,
                                   d.filename, d.collection_id,
                                   COALESCE(col.name, '') AS collection_name
                            FROM chunks c
                            JOIN documents d ON d.id = c.doc_id
                            LEFT JOIN collections col ON col.id = d.collection_id
                            WHERE c.id IN ({id_ph})
                            """,
                            top_ids,
                        ).fetchall()
                        rows_by_id = {int(r["id"]): r for r in hydrated_rows}
                        vec_passages: list[dict[str, Any]] = []
                        for norm_score, _neg_cidx, _neg_seq, cid in top_candidates:
                            r = rows_by_id.get(cid)
                            if r is None:
                                continue
                            vec_passages.append(
                                {
                                    "chunk_id": cid,
                                    "doc_id": r["doc_id"],
                                    "filename": r["filename"],
                                    "chunk_index": int(r["chunk_index"]),
                                    "heading": r["heading"] or "",
                                    "text": r["text"],
                                    "score": round(norm_score, 4),
                                    "collection_id": r["collection_id"] or "",
                                    "collection_name": r["collection_name"] or "",
                                    "retrieval_mode": "vector",
                                }
                            )
                        if vec_passages:
                            return {
                                "passages": vec_passages,
                                "retrieval_mode": "vector",
                                "embedding_model": query_embed_model
                                or first_chunk_embed_model,
                            }
                    else:
                        # Mixed scope: merge vector and full-scope lexical rankings via RRF
                        lex_ranked: list[tuple[int, int]] = []
                        lex_seen: set[int] = set()
                        has_uncovered_fts_match = False
                        if fts_expr:
                            try:
                                fts_rows = conn.execute(
                                    f"""
                                    SELECT c.id, c.chunk_index, bm25(chunks_fts) AS rank,
                                           (
                                               c.embedding IS NULL
                                               OR c.embedding_dim != ?
                                               OR c.embedding_model != ?
                                           ) AS is_uncovered
                                    FROM chunks_fts
                                    JOIN chunks c ON c.id = chunks_fts.rowid
                                    JOIN documents d ON d.id = c.doc_id
                                    WHERE chunks_fts MATCH ? AND ({scope_sql})
                                    ORDER BY rank ASC, c.chunk_index ASC
                                    LIMIT ?
                                    """,
                                    [q_dim, query_embed_model, fts_expr]
                                    + scope_params
                                    + [rrf_pool_k],
                                ).fetchall()
                                for r in fts_rows:
                                    cid = int(r["id"])
                                    cidx = int(r["chunk_index"])
                                    lex_ranked.append((cid, cidx))
                                    lex_seen.add(cid)
                                    if r["is_uncovered"]:
                                        has_uncovered_fts_match = True
                            except sqlite3.OperationalError:
                                _log.debug(
                                    "local_rag.retrieve: hybrid FTS5 MATCH failed, using token overlap",
                                    exc_info=True,
                                )

                        # Broad-query / substring fallback on uncovered chunks when FTS5 had no uncovered hit
                        if not has_uncovered_fts_match:
                            uncovered_fb_rows = conn.execute(
                                f"""
                                SELECT c.id, c.chunk_index, c.heading, c.text
                                FROM chunks c
                                JOIN documents d ON d.id = c.doc_id
                                WHERE ({scope_sql})
                                  AND (
                                      c.embedding IS NULL
                                      OR c.embedding_dim != ?
                                      OR c.embedding_model != ?
                                  )
                                ORDER BY c.chunk_index ASC
                                LIMIT 250
                                """,
                                scope_params + [q_dim, query_embed_model],
                            ).fetchall()
                            scored_uncovered: list[tuple[float, int, int, int]] = []
                            for r in uncovered_fb_rows:
                                cid = int(r["id"])
                                if cid in lex_seen:
                                    continue
                                hay = f"{r['heading']} {r['text']}".lower()
                                hits = (
                                    sum(1 for tok in tokens if tok in hay)
                                    if tokens
                                    else 0
                                )
                                sc = (
                                    round(min(0.85, hits / max(1, len(tokens))), 4)
                                    if tokens and hits > 0
                                    else 0.1
                                )
                                scored_uncovered.append(
                                    (sc, int(r["chunk_index"]), cid, hits)
                                )
                            scored_uncovered.sort(
                                key=lambda item: (-item[0], item[1], item[2])
                            )
                            vec_ids_set = {item[3] for item in top_candidates}
                            union_count = len(vec_ids_set | lex_seen)
                            include_zero_hit = not lex_ranked or union_count < top_k
                            for _sc, cidx, cid, hits in scored_uncovered:
                                if len(lex_ranked) >= rrf_pool_k:
                                    break
                                if hits > 0 or include_zero_hit:
                                    lex_ranked.append((cid, cidx))
                                    lex_seen.add(cid)

                        # Reciprocal Rank Fusion: sum 1 / (k + rank) across vector and lexical lists
                        rrf_scores: dict[int, float] = {}
                        chunk_indices: dict[int, int] = {}
                        for rank, (_norm_sc, neg_cidx, _neg_seq, cid) in enumerate(
                            top_candidates, start=1
                        ):
                            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (
                                _RRF_K + rank
                            )
                            chunk_indices[cid] = -neg_cidx
                        for rank, (cid, cidx) in enumerate(lex_ranked, start=1):
                            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (
                                _RRF_K + rank
                            )
                            chunk_indices.setdefault(cid, cidx)

                        max_possible = (
                            2.0 if (top_candidates and lex_ranked) else 1.0
                        ) / (_RRF_K + 1)
                        ranked_ids = sorted(
                            rrf_scores.keys(),
                            key=lambda cid: (
                                -rrf_scores[cid],
                                chunk_indices.get(cid, 0),
                                cid,
                            ),
                        )[:top_k]

                        if ranked_ids:
                            id_ph = ",".join("?" for _ in ranked_ids)
                            hydrated_rows = conn.execute(
                                f"""
                                SELECT c.id, c.doc_id, c.chunk_index, c.heading, c.text,
                                       d.filename, d.collection_id,
                                       COALESCE(col.name, '') AS collection_name
                                FROM chunks c
                                JOIN documents d ON d.id = c.doc_id
                                LEFT JOIN collections col ON col.id = d.collection_id
                                WHERE c.id IN ({id_ph})
                                """,
                                ranked_ids,
                            ).fetchall()
                            rows_by_id = {int(r["id"]): r for r in hydrated_rows}
                            hybrid_passages: list[dict[str, Any]] = []
                            for cid in ranked_ids:
                                r = rows_by_id.get(cid)
                                if r is None:
                                    continue
                                norm_rrf = round(
                                    min(
                                        1.0,
                                        max(0.0001, rrf_scores[cid] / max_possible),
                                    ),
                                    4,
                                )
                                hybrid_passages.append(
                                    {
                                        "chunk_id": cid,
                                        "doc_id": r["doc_id"],
                                        "filename": r["filename"],
                                        "chunk_index": int(r["chunk_index"]),
                                        "heading": r["heading"] or "",
                                        "text": r["text"],
                                        "score": norm_rrf,
                                        "collection_id": r["collection_id"] or "",
                                        "collection_name": r["collection_name"] or "",
                                        "retrieval_mode": "hybrid_rrf",
                                    }
                                )
                            if hybrid_passages:
                                return {
                                    "passages": hybrid_passages,
                                    "retrieval_mode": "hybrid_rrf",
                                    "embedding_model": query_embed_model
                                    or first_chunk_embed_model,
                                }

            # 4. Offline SQLite FTS5 BM25 fallback
            if fts_expr:
                try:
                    rows = conn.execute(
                        f"""
                        SELECT c.id, c.doc_id, c.chunk_index, c.heading, c.text,
                               d.filename, d.collection_id,
                               COALESCE(col.name, '') AS collection_name,
                               bm25(chunks_fts) AS rank
                        FROM chunks_fts
                        JOIN chunks c ON c.id = chunks_fts.rowid
                        JOIN documents d ON d.id = c.doc_id
                        LEFT JOIN collections col ON col.id = d.collection_id
                        WHERE chunks_fts MATCH ? AND ({scope_sql})
                        ORDER BY rank ASC, c.chunk_index ASC
                        LIMIT ?
                        """,
                        [fts_expr] + scope_params + [top_k],
                    ).fetchall()
                    for r in rows:
                        # SQLite bm25() returns negative values where more negative = better match
                        raw_bm = abs(float(r["rank"] or 0.0))
                        norm_score = round(
                            min(0.99, max(0.05, raw_bm / (1.0 + raw_bm))), 4
                        )
                        passages.append(
                            {
                                "chunk_id": int(r["id"]),
                                "doc_id": r["doc_id"],
                                "filename": r["filename"],
                                "chunk_index": int(r["chunk_index"]),
                                "heading": r["heading"] or "",
                                "text": r["text"],
                                "score": norm_score,
                                "collection_id": r["collection_id"] or "",
                                "collection_name": r["collection_name"] or "",
                                "retrieval_mode": "fts5_bm25",
                            }
                        )
                except sqlite3.OperationalError:
                    _log.debug(
                        "local_rag.retrieve: FTS5 MATCH failed, falling back to token overlap",
                        exc_info=True,
                    )

            # Graceful fallback if FTS5 yielded no hits (e.g. broad summary query)
            if not passages:
                all_rows = conn.execute(
                    f"""
                    SELECT c.id, c.doc_id, c.chunk_index, c.heading, c.text,
                           d.filename, d.collection_id,
                           COALESCE(col.name, '') AS collection_name
                    FROM chunks c
                    JOIN documents d ON d.id = c.doc_id
                    LEFT JOIN collections col ON col.id = d.collection_id
                    WHERE ({scope_sql})
                    ORDER BY c.chunk_index ASC
                    LIMIT 250
                    """,
                    scope_params,
                ).fetchall()
                scored_fb: list[tuple[float, dict[str, Any]]] = []
                for r in all_rows:
                    hay = f"{r['heading']} {r['text']}".lower()
                    hits = sum(1 for tok in tokens if tok in hay) if tokens else 0
                    sc = (
                        round(min(0.85, hits / max(1, len(tokens))), 4)
                        if tokens and hits > 0
                        else 0.1
                    )
                    scored_fb.append(
                        (
                            sc,
                            {
                                "chunk_id": int(r["id"]),
                                "doc_id": r["doc_id"],
                                "filename": r["filename"],
                                "chunk_index": int(r["chunk_index"]),
                                "heading": r["heading"] or "",
                                "text": r["text"],
                                "score": sc,
                                "collection_id": r["collection_id"] or "",
                                "collection_name": r["collection_name"] or "",
                                "retrieval_mode": "fts5_bm25",
                            },
                        )
                    )
                scored_fb.sort(key=lambda pair: (-pair[0], pair[1]["chunk_index"]))
                passages = [p for _, p in scored_fb[:top_k]]
        finally:
            if conn is not None:
                try:
                    if conn.in_transaction:
                        conn.rollback()
                finally:
                    conn.close()

        return {
            "passages": passages,
            "retrieval_mode": "fts5_bm25",
            "embedding_model": "",
        }
