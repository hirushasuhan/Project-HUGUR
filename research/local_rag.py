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

import hashlib
import logging
import math
import os
import re
import sqlite3
import struct
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

try:
    from data_verifier import DataVerifier
    from ingest import wrap_untrusted_envelope
except ModuleNotFoundError:
    from research.data_verifier import DataVerifier
    from research.ingest import wrap_untrusted_envelope

_log = logging.getLogger(__name__)

DEFAULT_RAG_CHAR_BUDGET = 12000
DEFAULT_CHUNK_SIZE = 1200
DEFAULT_CHUNK_OVERLAP = 200
DEFAULT_TOP_K = 6

EmbedFn = Callable[[List[str]], Tuple[Optional[List[List[float]]], str]]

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


def _pack_vector(vec: Sequence[float]) -> bytes:
    """Pack a sequence of floats into compact little-endian float32 bytes."""
    return struct.pack(f"<{len(vec)}f", *(float(v) for v in vec))


def _unpack_vector(blob: bytes, dim: int) -> Tuple[float, ...]:
    """Unpack little-endian float32 bytes into a tuple of floats."""
    if not blob or dim <= 0 or len(blob) != dim * 4:
        return ()
    return struct.unpack(f"<{dim}f", blob)


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Compute cosine similarity between two equal-length vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / (math.sqrt(na) * math.sqrt(nb))


def _detect_heading(line: str) -> Optional[str]:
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
) -> List[ChunkDraft]:
    """Split document text into overlapping, heading-aware chunks."""
    clean = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not clean:
        return []

    chunk_size = max(200, int(chunk_size))
    chunk_overlap = max(0, min(int(chunk_overlap), chunk_size // 2))

    # Segment into heading-labelled sections first
    sections: List[Tuple[str, str, int]] = []
    current_heading = ""
    buf_lines: List[str] = []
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

    drafts: List[ChunkDraft] = []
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


def _build_safe_fts5_query(query: str) -> Tuple[str, List[str]]:
    """Convert arbitrary user text into a safe FTS5 MATCH expression and token list."""
    raw_tokens = [t.lower() for t in _FTS_TOKEN_RE.findall(query or "")]
    filtered = [t for t in raw_tokens if t not in _STOP_WORDS]
    tokens = filtered if filtered else raw_tokens
    # Deduplicate preserving order and cap to 24 tokens
    seen: set[str] = set()
    uniq: List[str] = []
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
    passages: Sequence[Dict[str, Any]],
) -> Tuple[str, List[Dict[str, Any]], int]:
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
    envelopes: List[str] = []
    citations: List[Dict[str, Any]] = []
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

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path: Path = Path(db_path) if db_path is not None else get_rag_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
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

                    CREATE TRIGGER IF NOT EXISTS chunks_au AFTER UPDATE ON chunks BEGIN
                        INSERT INTO chunks_fts(chunks_fts, rowid, text, heading)
                        VALUES ('delete', old.id, old.text, old.heading);
                        INSERT INTO chunks_fts(rowid, text, heading)
                        VALUES (new.id, new.text, new.heading);
                    END;
                    """
                )
                conn.commit()
            finally:
                conn.close()

    # -------------------------------------------------------------- Collections
    def create_collection(self, name: str, description: str = "") -> Dict[str, Any]:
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

    def list_collections(self) -> List[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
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

                docs_by_col: Dict[str, List[Dict[str, Any]]] = {}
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

                out: List[Dict[str, Any]] = []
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
                conn.close()

    def get_collection(self, collection_id: str) -> Optional[Dict[str, Any]]:
        if not collection_id:
            return None
        for col in self.list_collections():
            if col["id"] == collection_id:
                return col
        return None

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
        collection_id: Optional[str] = None,
        session_id: str = "",
        embed_fn: Optional[EmbedFn] = None,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        chunk_overlap: int = DEFAULT_CHUNK_OVERLAP,
    ) -> Dict[str, Any]:
        """Chunk and persist a document into SQLite (FTS5 + optional float32 vectors)."""
        clean_name = (
            os.path.basename((filename or "document.txt").strip()) or "document.txt"
        )
        clean_text = (text or "").strip()
        if not clean_text:
            raise ValueError(f"Document '{clean_name}' has no extractable text.")

        content_hash = hashlib.sha256(clean_text.encode("utf-8")).hexdigest()
        norm_col_id = (collection_id or "").strip() or None
        norm_session_id = (session_id or "").strip()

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
                    return {
                        "id": existing["id"],
                        "collection_id": norm_col_id,
                        "filename": existing["filename"],
                        "file_type": existing["file_type"],
                        "char_count": int(existing["char_count"] or 0),
                        "chunk_count": int(existing["chunk_count"] or 0),
                        "embedding_model": existing["embedding_model"] or "",
                        "retrieval_mode": "vector"
                        if existing["embedding_model"]
                        else "fts5_bm25",
                        "deduplicated": True,
                    }
            finally:
                conn.close()

        drafts = chunk_document_text(
            clean_text, chunk_size=chunk_size, chunk_overlap=chunk_overlap
        )
        if not drafts:
            raise ValueError(f"Could not create text chunks for '{clean_name}'.")

        # Compute embeddings outside the SQLite write lock so concurrent reads stay responsive
        vectors: Optional[List[List[float]]] = None
        embed_model_used = ""
        if callable(embed_fn):
            try:
                batch_embed_fn: Optional[EmbedFn] = embed_fn
                fn_dict = getattr(embed_fn, "__dict__", None)
                prepare_batch = (
                    fn_dict.get("prepare_batch") if isinstance(fn_dict, dict) else None
                )
                if callable(prepare_batch):
                    batch_embed_fn = prepare_batch()
                if callable(batch_embed_fn):
                    batch_vectors: List[List[float]] = []
                    batch_size = 16
                    ok_all = True
                    for i in range(0, len(drafts), batch_size):
                        batch_texts = [d.text for d in drafts[i : i + batch_size]]
                        vecs, model_used = batch_embed_fn(batch_texts)
                        if (
                            vecs is None
                            or not isinstance(vecs, list)
                            or len(vecs) != len(batch_texts)
                        ):
                            ok_all = False
                            break
                        batch_vectors.extend(vecs)
                        if model_used:
                            embed_model_used = model_used
                    if ok_all and len(batch_vectors) == len(drafts):
                        vectors = batch_vectors
                    else:
                        embed_model_used = ""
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
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                        now,
                        now,
                    ),
                )
                chunk_rows = []
                for idx, draft in enumerate(drafts):
                    emb_blob: Optional[bytes] = None
                    emb_dim = 0
                    if vectors is not None:
                        vec = vectors[idx]
                        if vec:
                            emb_blob = _pack_vector(vec)
                            emb_dim = len(vec)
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
                            embed_model_used if emb_blob is not None else "",
                        )
                    )
                conn.executemany(
                    """
                    INSERT INTO chunks(
                        doc_id, chunk_index, heading, text,
                        char_start, char_end, token_est,
                        embedding, embedding_dim, embedding_model
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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

    def get_document(self, doc_id: str) -> Optional[Dict[str, Any]]:
        if not doc_id:
            return None
        with self._lock:
            conn = self._connect()
            try:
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

    # --------------------------------------------------------------- Retrieval
    def retrieve(
        self,
        query: str,
        doc_ids: Optional[Sequence[str]] = None,
        collection_ids: Optional[Sequence[str]] = None,
        top_k: int = DEFAULT_TOP_K,
        embed_fn: Optional[EmbedFn] = None,
    ) -> Dict[str, Any]:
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
        scope_clauses: List[str] = []
        scope_params: List[Any] = []
        if clean_doc_ids:
            ph = ",".join("?" for _ in clean_doc_ids)
            scope_clauses.append(f"d.id IN ({ph})")
            scope_params.extend(clean_doc_ids)
        if clean_col_ids:
            ph = ",".join("?" for _ in clean_col_ids)
            scope_clauses.append(f"d.collection_id IN ({ph})")
            scope_params.extend(clean_col_ids)
        scope_sql = " OR ".join(scope_clauses)

        # 1. Check whether scoped chunks have embeddings
        with self._lock:
            conn = self._connect()
            try:
                emb_rows = conn.execute(
                    f"""
                    SELECT c.id, c.doc_id, c.chunk_index, c.heading, c.text,
                           c.embedding, c.embedding_dim, c.embedding_model,
                           d.filename, d.collection_id,
                           COALESCE(col.name, '') AS collection_name
                    FROM chunks c
                    JOIN documents d ON d.id = c.doc_id
                    LEFT JOIN collections col ON col.id = d.collection_id
                    WHERE ({scope_sql}) AND c.embedding IS NOT NULL AND c.embedding_dim > 0
                    """,
                    scope_params,
                ).fetchall()
            finally:
                conn.close()

        # 2. Vector similarity path if embeddings exist and query embedding succeeds
        query_vec: Optional[List[float]] = None
        query_embed_model = ""
        if emb_rows and callable(embed_fn) and (query or "").strip():
            try:
                vecs, model_used = embed_fn([query.strip()])
                if vecs and isinstance(vecs, list) and len(vecs) == 1 and vecs[0]:
                    query_vec = [float(x) for x in vecs[0]]
                    query_embed_model = model_used or ""
            except Exception:
                _log.debug(
                    "local_rag.retrieve: query embedding failed, falling back to FTS5 BM25",
                    exc_info=True,
                )
                query_vec = None

        if query_vec is not None and emb_rows:
            q_dim = len(query_vec)
            # Optional small FTS5 lexical boost for exact section/identifier matches
            fts_boost: Dict[int, float] = {}
            fts_expr, _ = _build_safe_fts5_query(query)
            if fts_expr:
                with self._lock:
                    conn = self._connect()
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
                    finally:
                        conn.close()

            scored: List[Tuple[float, Dict[str, Any]]] = []
            for r in emb_rows:
                dim = int(r["embedding_dim"] or 0)
                if dim != q_dim:
                    continue
                vec = _unpack_vector(r["embedding"], dim)
                if not vec:
                    continue
                cos = _cosine_similarity(query_vec, vec)
                # Map cosine [-1, 1] -> [0, 1] and add modest lexical boost
                norm_score = max(
                    0.0, min(1.0, (cos + 1.0) / 2.0 + fts_boost.get(int(r["id"]), 0.0))
                )
                scored.append(
                    (
                        norm_score,
                        {
                            "chunk_id": int(r["id"]),
                            "doc_id": r["doc_id"],
                            "filename": r["filename"],
                            "chunk_index": int(r["chunk_index"]),
                            "heading": r["heading"] or "",
                            "text": r["text"],
                            "score": round(norm_score, 4),
                            "collection_id": r["collection_id"] or "",
                            "collection_name": r["collection_name"] or "",
                            "retrieval_mode": "vector",
                        },
                    )
                )
            if scored:
                scored.sort(key=lambda pair: (-pair[0], pair[1]["chunk_index"]))
                return {
                    "passages": [p for _, p in scored[:top_k]],
                    "retrieval_mode": "vector",
                    "embedding_model": query_embed_model
                    or str(emb_rows[0]["embedding_model"] or ""),
                }

        # 3. Offline SQLite FTS5 BM25 fallback
        fts_expr, tokens = _build_safe_fts5_query(query)
        passages: List[Dict[str, Any]] = []
        with self._lock:
            conn = self._connect()
            try:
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
                    scored_fb: List[Tuple[float, Dict[str, Any]]] = []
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
                conn.close()

        return {
            "passages": passages,
            "retrieval_mode": "fts5_bm25",
            "embedding_model": "",
        }
