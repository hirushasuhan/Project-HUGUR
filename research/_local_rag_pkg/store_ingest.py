"""Internal store_ingest submodule for research.local_rag."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from research import ephemeral_policy
from research._local_rag_pkg.vectors import (
    DEFAULT_CHUNK_OVERLAP,
    DEFAULT_CHUNK_SIZE,
    DEFAULT_VECTOR_CACHE_MAX_BYTES,
    EmbedFn,
    _CachedDocVectors,
    _compute_embeddings_in_batches,
    _log,
    _pack_vector,
    _prepare_batch_embed_fn,
    _resolve_active_embed_model,
    _vector_norm,
    chunk_document_text,
    get_rag_db_path,
)


class _LocalRAGIngestMixin:
    """Schema, collection CRUD, indexing, and cache management mixin for LocalRAGStore."""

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
                        embed_model_used = (embed_model_used or "").strip()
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
                    self._before_internal_write_locked()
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
                        self._after_internal_write_locked([doc_id])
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
                model_used = (model_used or "").strip()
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
            for (cid, _txt), vec in zip(chunk_pairs, vecs, strict=True):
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
                self._before_internal_write_locked()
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
                    self._after_internal_write_locked([doc_id])
                finally:
                    conn.close()
            chunks_reembedded += len(update_rows)
            last_embed_model = model_used

        if touched_collections:
            now = time.time()
            with self._lock:
                self._before_internal_write_locked()
                conn = self._connect()
                try:
                    conn.executemany(
                        "UPDATE collections SET updated_at = ? WHERE id = ?",
                        [(now, cid) for cid in touched_collections],
                    )
                    conn.commit()
                    self._after_internal_write_locked([])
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
