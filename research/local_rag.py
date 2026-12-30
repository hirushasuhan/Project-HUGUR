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
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import numpy as _np  # type: ignore[import-not-found]
except ImportError:
    _np = None

try:
    import ephemeral_policy
    from data_verifier import DataVerifier
    from ingest import wrap_untrusted_envelope
except ModuleNotFoundError:
    from research import ephemeral_policy
    from research.data_verifier import DataVerifier
    from research.ingest import wrap_untrusted_envelope

_log = logging.getLogger(__name__)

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

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path: Path = Path(db_path) if db_path is not None else get_rag_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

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

    def delete_collection(self, collection_id: str) -> bool:
        if not collection_id:
            return False
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "DELETE FROM collections WHERE id = ?", (collection_id,)
                )
                conn.commit()
                return cur.rowcount > 0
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

            if (
                backfill_vectors is None
                or len(backfill_vectors) != len(backfill_chunks)
                or not backfill_model
            ):
                return existing_meta

            update_rows: list[tuple[bytes, int, float, str, int]] = []
            for (cid, _txt), vec in zip(backfill_chunks, backfill_vectors):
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

        doc_id = f"doc_{uuid.uuid4().hex[:12]}"
        now = time.time()

        with self._lock:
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
                return cur.rowcount > 0
            finally:
                conn.close()

    def reindex(
        self,
        embed_fn: EmbedFn | None = None,
        chunk_size: int | None = None,
        chunk_overlap: int | None = None,
        collection_id: str | None = None,
    ) -> dict[str, Any]:
        """Re-embed all stored chunks with the active embedding model and re-chunk
        documents that have stored source_text when chunk parameters are supplied.
        """
        rechunk_requested = chunk_size is not None
        resolved_chunk_size = int(chunk_size) if chunk_size is not None else 0
        resolved_chunk_overlap = int(chunk_overlap) if chunk_overlap is not None else 0
        if rechunk_requested:
            if resolved_chunk_size < 1:
                raise ValueError("chunk_size must be a positive integer.")
            if (
                resolved_chunk_overlap < 0
                or resolved_chunk_overlap >= resolved_chunk_size
            ):
                raise ValueError("chunk_overlap must be >= 0 and less than chunk_size.")

        norm_col_id = (collection_id or "").strip() or None
        with self._lock:
            conn = self._connect()
            try:
                if norm_col_id is not None:
                    doc_rows = conn.execute(
                        "SELECT id, collection_id, filename, source_text "
                        "FROM documents WHERE collection_id = ? ORDER BY created_at ASC",
                        (norm_col_id,),
                    ).fetchall()
                else:
                    doc_rows = conn.execute(
                        "SELECT id, collection_id, filename, source_text "
                        "FROM documents ORDER BY created_at ASC"
                    ).fetchall()
            finally:
                conn.close()

        batch_embed_fn = (
            _prepare_batch_embed_fn(embed_fn) if callable(embed_fn) else None
        )
        documents_processed = 0
        documents_rechunked = 0
        chunks_reembedded = 0
        total_chunks = 0
        last_embed_model = ""
        touched_collections: set[str] = set()

        for drow in doc_rows:
            doc_id = str(drow["id"])
            doc_col_id = str(drow["collection_id"] or "").strip() or None
            source_text = str(drow["source_text"] or "").strip()
            documents_processed += 1

            if rechunk_requested and source_text:
                drafts = chunk_document_text(
                    source_text,
                    chunk_size=resolved_chunk_size,
                    chunk_overlap=resolved_chunk_overlap,
                )
                if not drafts:
                    continue
                vectors: list[list[float]] | None = None
                embed_model_used = ""
                if batch_embed_fn is not None:
                    try:
                        vectors, embed_model_used = _compute_embeddings_in_batches(
                            [d.text for d in drafts], batch_embed_fn
                        )
                    except Exception:
                        _log.debug(
                            "local_rag.reindex: embedding failed during re-chunk for %s",
                            doc_id,
                            exc_info=True,
                        )
                        vectors = None
                        embed_model_used = ""

                now = time.time()
                chunk_rows = []
                embedded_for_doc = 0
                for idx, draft in enumerate(drafts):
                    emb_blob: bytes | None = None
                    emb_dim = 0
                    emb_norm = 0.0
                    if vectors is not None and idx < len(vectors) and vectors[idx]:
                        vec = vectors[idx]
                        norm = _vector_norm(vec)
                        if norm > 0.0:
                            emb_blob = _pack_vector(vec)
                            emb_dim = len(vec)
                            emb_norm = norm
                            embedded_for_doc += 1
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
                with self._lock:
                    conn = self._connect()
                    try:
                        exists = conn.execute(
                            "SELECT 1 FROM documents WHERE id = ?", (doc_id,)
                        ).fetchone()
                        if not exists:
                            continue
                        conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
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
                        conn.execute(
                            "UPDATE documents SET chunk_count = ?, embedding_model = ?, updated_at = ? WHERE id = ?",
                            (
                                len(drafts),
                                embed_model_used
                                if embedded_for_doc == len(drafts)
                                else "",
                                now,
                                doc_id,
                            ),
                        )
                        if doc_col_id:
                            touched_collections.add(doc_col_id)
                        conn.commit()
                    finally:
                        conn.close()
                documents_rechunked += 1
                total_chunks += len(drafts)
                chunks_reembedded += embedded_for_doc
                if embed_model_used and embedded_for_doc > 0:
                    last_embed_model = embed_model_used
                continue

            # Re-embed existing chunks for documents without stored source_text (or when not re-chunking)
            with self._lock:
                conn = self._connect()
                try:
                    crows = conn.execute(
                        "SELECT id, text FROM chunks WHERE doc_id = ? ORDER BY chunk_index ASC",
                        (doc_id,),
                    ).fetchall()
                finally:
                    conn.close()
            total_chunks += len(crows)
            if not crows or batch_embed_fn is None:
                continue

            chunk_pairs = [(int(r["id"]), str(r["text"])) for r in crows]
            try:
                vecs, model_used = _compute_embeddings_in_batches(
                    [p[1] for p in chunk_pairs], batch_embed_fn
                )
            except Exception:
                _log.debug(
                    "local_rag.reindex: embedding failed for %s",
                    doc_id,
                    exc_info=True,
                )
                continue

            if vecs is None or len(vecs) != len(chunk_pairs) or not model_used:
                continue

            update_rows: list[tuple[bytes, int, float, str, int]] = []
            valid_all = True
            for (cid, _txt), vec in zip(chunk_pairs, vecs):
                if not vec:
                    valid_all = False
                    break
                norm = _vector_norm(vec)
                if norm <= 0.0:
                    valid_all = False
                    break
                update_rows.append((_pack_vector(vec), len(vec), norm, model_used, cid))
            if not valid_all:
                continue

            now = time.time()
            with self._lock:
                conn = self._connect()
                try:
                    cur = conn.execute(
                        "UPDATE documents SET embedding_model = ?, updated_at = ? WHERE id = ?",
                        (model_used, now, doc_id),
                    )
                    if cur.rowcount == 0:
                        continue
                    conn.executemany(
                        """
                        UPDATE chunks
                        SET embedding = ?, embedding_dim = ?, embedding_norm = ?, embedding_model = ?
                        WHERE id = ?
                        """,
                        update_rows,
                    )
                    if doc_col_id:
                        touched_collections.add(doc_col_id)
                    conn.commit()
                finally:
                    conn.close()
            chunks_reembedded += len(update_rows)
            last_embed_model = model_used

        if touched_collections:
            now = time.time()
            with self._lock:
                conn = self._connect()
                try:
                    conn.executemany(
                        "UPDATE collections SET updated_at = ? WHERE id = ?",
                        [(now, cid) for cid in touched_collections],
                    )
                    conn.commit()
                finally:
                    conn.close()

        return {
            "documents_processed": documents_processed,
            "documents_rechunked": documents_rechunked,
            "chunks_reembedded": chunks_reembedded,
            "total_chunks": total_chunks,
            "embedding_model": last_embed_model,
            "retrieval_mode": "vector" if last_embed_model else "fts5_bm25",
        }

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
                          AND c.embedding IS NOT NULL
                          AND c.embedding_dim > 0
                          AND TRIM(COALESCE(c.embedding_model, '')) = ?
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
                        WHERE ({scope_sql}) AND c.embedding IS NOT NULL AND c.embedding_dim > 0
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
                          c.embedding IS NULL
                          OR c.embedding_dim != ?
                          OR TRIM(COALESCE(c.embedding_model, '')) != ?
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

                # Stream minimal vector rows and keep top candidates in a bounded min-heap
                heap_limit = rrf_pool_k if has_uncovered_chunks else top_k
                top_heap: list[tuple[float, int, int, int]] = []
                first_chunk_embed_model = ""
                seq = 0
                cur = conn.cursor()
                cur.row_factory = None
                try:
                    cur.execute(
                        f"""
                        SELECT c.id, c.chunk_index, c.embedding, c.embedding_norm, c.embedding_model
                        FROM chunks c
                        JOIN documents d ON d.id = c.doc_id
                        WHERE ({scope_sql})
                          AND c.embedding IS NOT NULL
                          AND c.embedding_dim = ?
                          AND TRIM(COALESCE(c.embedding_model, '')) = ?
                        """,
                        scope_params + [q_dim, query_embed_model],
                    )
                    while True:
                        batch = cur.fetchmany(_VECTOR_BATCH_SIZE)
                        if not batch:
                            break
                        for (
                            chunk_id,
                            chunk_index,
                            blob,
                            stored_norm,
                            emb_model,
                        ) in batch:
                            if not first_chunk_embed_model and emb_model:
                                first_chunk_embed_model = str(emb_model)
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
                                continue
                            cid = int(chunk_id)
                            cidx = int(chunk_index)
                            # Map cosine [-1, 1] -> [0, 1] and add modest lexical boost
                            norm_score = max(
                                0.0,
                                min(
                                    1.0,
                                    (cos + 1.0) / 2.0 + fts_boost.get(cid, 0.0),
                                ),
                            )
                            entry = (norm_score, -cidx, -seq, cid)
                            seq += 1
                            if len(top_heap) < heap_limit:
                                heapq.heappush(top_heap, entry)
                            elif entry > top_heap[0]:
                                heapq.heapreplace(top_heap, entry)
                finally:
                    cur.close()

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
                                               OR TRIM(COALESCE(c.embedding_model, '')) != ?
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
                                      OR TRIM(COALESCE(c.embedding_model, '')) != ?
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
