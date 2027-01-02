"""Streaming document pagination and cross-document embedding batching for LocalRAGStore.reindex()."""

from __future__ import annotations

import logging
import sqlite3
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

_log = logging.getLogger(__name__)

_DOC_ID_BATCH_SIZE = 500
REINDEX_DOC_PAGE_SIZE = 32
REINDEX_EMBED_BATCH_SIZE = 16

EmbedFn = Callable[[list[str]], tuple[list[list[float]] | None, str]]


@dataclass
class PendingReindexDoc:
    """In-flight document waiting for cross-document embedding and batched DB commit."""

    doc_id: str
    collection_id: str | None
    mode: Literal["rechunk", "reembed"]
    drafts: list[Any] = field(default_factory=list)
    chunk_pairs: list[tuple[int, str]] = field(default_factory=list)
    vectors: list[list[float] | None] = field(default_factory=list)
    embedded_count: int = 0
    embed_model_used: str = ""
    failed: bool = False

    def chunk_count(self) -> int:
        return len(self.drafts) if self.mode == "rechunk" else len(self.chunk_pairs)

    def chunk_texts(self) -> list[str]:
        if self.mode == "rechunk":
            return [str(d.text) for d in self.drafts]
        return [pair[1] for pair in self.chunk_pairs]


def fetch_reindex_doc_page(
    conn: sqlite3.Connection,
    norm_col_id: str | None,
    rechunk_requested: bool,
    cursor: tuple[float, str] | None,
    page_size: int = REINDEX_DOC_PAGE_SIZE,
) -> list[sqlite3.Row]:
    """Stream one bounded keyset-paginated page of documents ordered by created_at ASC, id ASC."""
    source_col = "source_text" if rechunk_requested else "'' AS source_text"
    params: list[Any] = []
    where_clauses: list[str] = []
    if norm_col_id is not None:
        where_clauses.append("collection_id = ?")
        params.append(norm_col_id)
    if cursor is not None:
        where_clauses.append("(created_at > ? OR (created_at = ? AND id > ?))")
        params.extend([cursor[0], cursor[0], cursor[1]])
    where_sql = f"WHERE {' AND '.join(where_clauses)} " if where_clauses else ""
    params.append(page_size)
    return conn.execute(
        f"SELECT id, collection_id, created_at, {source_col} "
        f"FROM documents {where_sql}"
        "ORDER BY created_at ASC, id ASC LIMIT ?",
        params,
    ).fetchall()


def fetch_reindex_chunks_for_docs(
    conn: sqlite3.Connection,
    doc_ids: Sequence[str],
) -> dict[str, list[tuple[int, str]]]:
    """Fetch ordered (chunk_id, text) pairs for a batch of documents on the shared connection."""
    chunks_by_doc: dict[str, list[tuple[int, str]]] = {d: [] for d in doc_ids}
    if not doc_ids:
        return chunks_by_doc
    for start in range(0, len(doc_ids), _DOC_ID_BATCH_SIZE):
        batch_ids = list(doc_ids[start : start + _DOC_ID_BATCH_SIZE])
        placeholders = ",".join("?" for _ in batch_ids)
        rows = conn.execute(
            f"SELECT id, doc_id, text FROM chunks "
            f"WHERE doc_id IN ({placeholders}) "
            f"ORDER BY doc_id ASC, chunk_index ASC",
            batch_ids,
        ).fetchall()
        for row in rows:
            chunks_by_doc[str(row["doc_id"])].append((int(row["id"]), str(row["text"])))
    return chunks_by_doc


def embed_reindex_batch_slice(
    slice_items: list[tuple[PendingReindexDoc, int, str]],
    embed_queue: deque[tuple[PendingReindexDoc, int, str]],
    batch_embed_fn: EmbedFn,
    embed_batches_fn: Callable[
        [Sequence[str], EmbedFn, int], tuple[list[list[float]] | None, str]
    ],
    batch_size: int = REINDEX_EMBED_BATCH_SIZE,
) -> list[PendingReindexDoc]:
    """Embed a cross-document chunk slice outside self._lock with per-document fallback isolation."""
    if not slice_items:
        return []
    texts = [item[2] for item in slice_items]
    vectors: list[list[float]] | None = None
    model_used = ""
    batch_ok = False
    try:
        vectors, model_used = embed_batches_fn(texts, batch_embed_fn, batch_size)
        model_used = (model_used or "").strip()
        batch_ok = vectors is not None and len(vectors) == len(slice_items)
    except Exception:
        _log.debug(
            "local_rag.reindex: batched embedding failed; retrying documents individually",
            exc_info=True,
        )
        batch_ok = False

    ready_docs: list[PendingReindexDoc] = []
    if batch_ok and vectors is not None:
        for (pending_doc, chunk_idx, _txt), vec in zip(
            slice_items, vectors, strict=True
        ):
            pending_doc.vectors[chunk_idx] = vec
            pending_doc.embedded_count += 1
            if model_used:
                pending_doc.embed_model_used = model_used
            if pending_doc.embedded_count == pending_doc.chunk_count():
                ready_docs.append(pending_doc)
        return ready_docs

    # Isolate failures by retrying each affected document individually.
    affected_docs: list[PendingReindexDoc] = []
    affected_ids: set[str] = set()
    for pending_doc, _chunk_idx, _txt in slice_items:
        if pending_doc.doc_id not in affected_ids:
            affected_ids.add(pending_doc.doc_id)
            affected_docs.append(pending_doc)

    if embed_queue:
        remaining_queue: deque[tuple[PendingReindexDoc, int, str]] = deque(
            item for item in embed_queue if item[0].doc_id not in affected_ids
        )
        embed_queue.clear()
        embed_queue.extend(remaining_queue)

    for pending_doc in affected_docs:
        doc_texts = pending_doc.chunk_texts()
        try:
            doc_vecs, doc_model = embed_batches_fn(
                doc_texts, batch_embed_fn, batch_size
            )
            doc_model = (doc_model or "").strip()
        except Exception:
            _log.debug(
                "local_rag.reindex: individual embedding retry failed for %s",
                pending_doc.doc_id,
                exc_info=True,
            )
            doc_vecs = None
            doc_model = ""

        if doc_vecs is not None and len(doc_vecs) == len(doc_texts):
            pending_doc.vectors = list(doc_vecs)
            pending_doc.embedded_count = len(doc_texts)
            pending_doc.embed_model_used = doc_model
            pending_doc.failed = False
        else:
            pending_doc.vectors = [None] * len(doc_texts)
            pending_doc.embedded_count = len(doc_texts)
            pending_doc.embed_model_used = ""
            pending_doc.failed = True
        ready_docs.append(pending_doc)

    return ready_docs


def commit_reindex_batch(
    store: Any,
    conn: sqlite3.Connection,
    ready_docs: Sequence[PendingReindexDoc],
    vector_norm_fn: Callable[[Sequence[float]], float],
    pack_vector_fn: Callable[[Sequence[float]], bytes],
) -> tuple[int, int, int, str, bool]:
    """Apply completed document updates in a single transaction on the shared connection."""
    if not ready_docs:
        return 0, 0, 0, "", False

    prepared_writes: list[tuple[PendingReindexDoc, list[tuple[Any, ...]], int]] = []
    for doc in ready_docs:
        if doc.mode == "rechunk":
            chunk_rows: list[tuple[Any, ...]] = []
            embedded_for_doc = 0
            embed_model = doc.embed_model_used
            for idx, draft in enumerate(doc.drafts):
                emb_blob: bytes | None = None
                emb_dim = 0
                emb_norm = 0.0
                vec = (
                    doc.vectors[idx]
                    if not doc.failed and idx < len(doc.vectors)
                    else None
                )
                if vec:
                    norm = vector_norm_fn(vec)
                    if norm > 0.0:
                        emb_blob = pack_vector_fn(vec)
                        emb_dim = len(vec)
                        emb_norm = norm
                        embedded_for_doc += 1
                chunk_rows.append(
                    (
                        doc.doc_id,
                        draft.chunk_index,
                        draft.heading,
                        draft.text,
                        draft.char_start,
                        draft.char_end,
                        draft.token_est,
                        emb_blob,
                        emb_dim,
                        emb_norm,
                        embed_model if emb_blob is not None else "",
                    )
                )
            prepared_writes.append((doc, chunk_rows, embedded_for_doc))
            continue

        # Re-embed-only document: only write if all vectors and model are valid.
        if (
            doc.failed
            or not doc.embed_model_used
            or len(doc.vectors) != len(doc.chunk_pairs)
        ):
            continue
        update_rows: list[tuple[Any, ...]] = []
        valid_all = True
        for (cid, _txt), vec in zip(doc.chunk_pairs, doc.vectors, strict=True):
            if not vec:
                valid_all = False
                break
            norm = vector_norm_fn(vec)
            if norm <= 0.0:
                valid_all = False
                break
            update_rows.append(
                (pack_vector_fn(vec), len(vec), norm, doc.embed_model_used, cid)
            )
        if valid_all:
            prepared_writes.append((doc, update_rows, len(update_rows)))

    if not prepared_writes:
        return 0, 0, 0, "", False

    now = time.time()
    rechunked_delta = 0
    total_chunks_delta = 0
    chunks_reembedded_delta = 0
    last_model = ""
    committed_doc_ids: list[str] = []
    batch_touched_collections: set[str] = set()

    with store._lock:
        store._before_internal_write_locked()
        try:
            for doc, rows, embedded_for_doc in prepared_writes:
                if doc.mode == "rechunk":
                    exists = conn.execute(
                        "SELECT 1 FROM documents WHERE id = ?", (doc.doc_id,)
                    ).fetchone()
                    if not exists:
                        continue
                    conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc.doc_id,))
                    conn.executemany(
                        """
                        INSERT INTO chunks(
                            doc_id, chunk_index, heading, text,
                            char_start, char_end, token_est,
                            embedding, embedding_dim, embedding_norm, embedding_model
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        rows,
                    )
                    conn.execute(
                        "UPDATE documents SET chunk_count = ?, embedding_model = ?, updated_at = ? WHERE id = ?",
                        (
                            len(doc.drafts),
                            doc.embed_model_used
                            if embedded_for_doc == len(doc.drafts)
                            else "",
                            now,
                            doc.doc_id,
                        ),
                    )
                    committed_doc_ids.append(doc.doc_id)
                    if doc.collection_id:
                        batch_touched_collections.add(doc.collection_id)
                    rechunked_delta += 1
                    total_chunks_delta += len(doc.drafts)
                    chunks_reembedded_delta += embedded_for_doc
                    if doc.embed_model_used and embedded_for_doc > 0:
                        last_model = doc.embed_model_used
                else:
                    cur = conn.execute(
                        "UPDATE documents SET embedding_model = ?, updated_at = ? WHERE id = ?",
                        (doc.embed_model_used, now, doc.doc_id),
                    )
                    if cur.rowcount == 0:
                        continue
                    conn.executemany(
                        """
                        UPDATE chunks
                        SET embedding = ?, embedding_dim = ?, embedding_norm = ?, embedding_model = ?
                        WHERE id = ?
                        """,
                        rows,
                    )
                    committed_doc_ids.append(doc.doc_id)
                    if doc.collection_id:
                        batch_touched_collections.add(doc.collection_id)
                    chunks_reembedded_delta += embedded_for_doc
                    last_model = doc.embed_model_used

            if not committed_doc_ids:
                if conn.in_transaction:
                    conn.rollback()
                return 0, 0, 0, "", False

            if batch_touched_collections:
                conn.executemany(
                    "UPDATE collections SET updated_at = ? WHERE id = ?",
                    [(now, cid) for cid in batch_touched_collections],
                )
            conn.commit()
            store._after_internal_write_locked(committed_doc_ids)
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise

    return (
        rechunked_delta,
        total_chunks_delta,
        chunks_reembedded_delta,
        last_model,
        True,
    )


def run_reindex(
    store: Any,
    *,
    embed_fn: EmbedFn | None,
    chunk_size: int | None,
    chunk_overlap: int | None,
    collection_id: str | None,
    progress_callback: Callable[[dict[str, Any]], None] | None,
    chunk_text_fn: Callable[..., list[Any]],
    prepare_batch_fn: Callable[[EmbedFn], EmbedFn | None],
    embed_batches_fn: Callable[
        [Sequence[str], EmbedFn, int], tuple[list[list[float]] | None, str]
    ],
    vector_norm_fn: Callable[[Sequence[float]], float],
    pack_vector_fn: Callable[[Sequence[float]], bytes],
) -> dict[str, Any]:
    """Execute streaming, cross-document batched re-indexing over a shared SQLite connection."""
    rechunk_requested = chunk_size is not None
    resolved_chunk_size = int(chunk_size) if chunk_size is not None else 0
    resolved_chunk_overlap = int(chunk_overlap) if chunk_overlap is not None else 0
    if rechunk_requested:
        if resolved_chunk_size < 1:
            raise ValueError("chunk_size must be a positive integer.")
        if resolved_chunk_overlap < 0 or resolved_chunk_overlap >= resolved_chunk_size:
            raise ValueError("chunk_overlap must be >= 0 and less than chunk_size.")

    norm_col_id = (collection_id or "").strip() or None
    batch_embed_fn = prepare_batch_fn(embed_fn) if callable(embed_fn) else None
    documents_processed = 0
    documents_rechunked = 0
    chunks_reembedded = 0
    total_chunks = 0
    last_embed_model = ""

    embed_queue: deque[tuple[PendingReindexDoc, int, str]] = deque()
    pending_ready: list[PendingReindexDoc] = []

    def _notify_progress() -> None:
        if progress_callback is None:
            return
        try:
            progress_callback(
                {
                    "documents_processed": documents_processed,
                    "documents_rechunked": documents_rechunked,
                    "chunks_reembedded": chunks_reembedded,
                    "total_chunks": total_chunks,
                }
            )
        except Exception:
            _log.debug(
                "local_rag.reindex: progress_callback raised",
                exc_info=True,
            )

    def _flush_ready(conn: sqlite3.Connection) -> None:
        nonlocal documents_processed, documents_rechunked, chunks_reembedded
        nonlocal total_chunks, last_embed_model
        if not pending_ready:
            return
        batch_docs = list(pending_ready)
        pending_ready.clear()
        documents_processed += len(batch_docs)
        rechunked_d, chunks_d, reembedded_d, batch_model, committed = (
            commit_reindex_batch(
                store, conn, batch_docs, vector_norm_fn, pack_vector_fn
            )
        )
        documents_rechunked += rechunked_d
        total_chunks += chunks_d
        chunks_reembedded += reembedded_d
        if batch_model:
            last_embed_model = batch_model
        if committed:
            _notify_progress()

    def _drain_embed_queue(conn: sqlite3.Connection, *, flush_all: bool) -> None:
        if batch_embed_fn is None:
            return
        while embed_queue and (
            flush_all or len(embed_queue) >= REINDEX_EMBED_BATCH_SIZE
        ):
            take = (
                len(embed_queue)
                if flush_all and len(embed_queue) < REINDEX_EMBED_BATCH_SIZE
                else REINDEX_EMBED_BATCH_SIZE
            )
            slice_items = [embed_queue.popleft() for _ in range(take)]
            ready = embed_reindex_batch_slice(
                slice_items,
                embed_queue,
                batch_embed_fn,
                embed_batches_fn,
                batch_size=REINDEX_EMBED_BATCH_SIZE,
            )
            if ready:
                pending_ready.extend(ready)
                _flush_ready(conn)

    conn = store._connect()
    try:
        cursor: tuple[float, str] | None = None
        while True:
            with store._lock:
                page_rows = store._fetch_reindex_doc_page(
                    conn,
                    norm_col_id=norm_col_id,
                    rechunk_requested=rechunk_requested,
                    cursor=cursor,
                    page_size=REINDEX_DOC_PAGE_SIZE,
                )
                if not page_rows:
                    break
                last_row = page_rows[-1]
                cursor = (float(last_row["created_at"]), str(last_row["id"]))

                reembed_doc_ids = [
                    str(drow["id"])
                    for drow in page_rows
                    if not (
                        rechunk_requested and str(drow["source_text"] or "").strip()
                    )
                ]
                chunks_by_doc = (
                    fetch_reindex_chunks_for_docs(conn, reembed_doc_ids)
                    if reembed_doc_ids
                    else {}
                )

            for drow in page_rows:
                doc_id = str(drow["id"])
                doc_col_id = str(drow["collection_id"] or "").strip() or None
                source_text = str(drow["source_text"] or "").strip()

                if rechunk_requested and source_text:
                    drafts = chunk_text_fn(
                        source_text,
                        chunk_size=resolved_chunk_size,
                        chunk_overlap=resolved_chunk_overlap,
                    )
                    if not drafts:
                        documents_processed += 1
                        continue
                    pending_doc = PendingReindexDoc(
                        doc_id=doc_id,
                        collection_id=doc_col_id,
                        mode="rechunk",
                        drafts=drafts,
                        vectors=[None] * len(drafts),
                    )
                    if batch_embed_fn is None:
                        pending_ready.append(pending_doc)
                        if len(pending_ready) >= REINDEX_DOC_PAGE_SIZE:
                            _flush_ready(conn)
                    else:
                        for idx, draft in enumerate(drafts):
                            embed_queue.append((pending_doc, idx, str(draft.text)))
                        _drain_embed_queue(conn, flush_all=False)
                    continue

                chunk_pairs = chunks_by_doc.get(doc_id, [])
                total_chunks += len(chunk_pairs)
                if not chunk_pairs or batch_embed_fn is None:
                    documents_processed += 1
                    continue

                pending_doc = PendingReindexDoc(
                    doc_id=doc_id,
                    collection_id=doc_col_id,
                    mode="reembed",
                    chunk_pairs=chunk_pairs,
                    vectors=[None] * len(chunk_pairs),
                )
                for idx, (_cid, chunk_text) in enumerate(chunk_pairs):
                    embed_queue.append((pending_doc, idx, chunk_text))
                _drain_embed_queue(conn, flush_all=False)

            if len(page_rows) < REINDEX_DOC_PAGE_SIZE:
                break

        _drain_embed_queue(conn, flush_all=True)
        _flush_ready(conn)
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
