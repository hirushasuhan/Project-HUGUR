"""Internal store_query submodule for research.local_rag."""

from __future__ import annotations

import heapq
import math
import sqlite3
from collections.abc import Sequence
from typing import Any

from research._local_rag_pkg.store_ingest import _LocalRAGIngestMixin
from research._local_rag_pkg.vectors import (
    _DOC_ID_BATCH_SIZE,
    _RRF_K,
    _VECTOR_BATCH_SIZE,
    DEFAULT_TOP_K,
    EmbedFn,
    _build_numpy_matrix_from_arrays,
    _build_safe_fts5_query,
    _build_unit_numpy_row,
    _build_unit_vector_array,
    _CachedDocVectors,
    _dot_product,
    _is_vectorized_numpy,
    _log,
    _np,
    _prepare_query_unit_vector,
    _resolve_active_embed_model,
    _score_vector_blob,
)


class _LocalRAGQueryMixin(_LocalRAGIngestMixin):
    """Hybrid FTS5 + dense vector retrieval mixin for LocalRAGStore."""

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
