"""Local Hybrid RAG Store (SQLite FTS5 + Dense Vector) facade.

Delegates implementation to cohesive internal submodules under ``research._local_rag_pkg``
while preserving full public and internal symbol compatibility on ``research.local_rag``.
"""

from __future__ import annotations

import array as array
import hashlib as hashlib
import heapq as heapq
import importlib as importlib
import logging as logging
import math as math
import operator as operator
import os as os
import re as re
import sqlite3 as sqlite3
import struct as struct
import sys as sys
import threading as threading
import time as time
import uuid as uuid
from collections import OrderedDict as OrderedDict
from collections.abc import Callable as Callable
from collections.abc import Iterable as Iterable
from collections.abc import Sequence as Sequence
from dataclasses import dataclass as dataclass
from pathlib import Path as Path
from typing import Any as Any

from research import ephemeral_policy as ephemeral_policy
from research._facade_utils import (
    enable_facade_patch_propagation as _enable_facade_sync,
)
from research._local_rag_pkg import store_ingest as _rag_ingest
from research._local_rag_pkg import store_query as _rag_query
from research._local_rag_pkg import vectors as _rag_vectors
from research._local_rag_pkg.store_ingest import _LocalRAGIngestMixin
from research._local_rag_pkg.store_query import _LocalRAGQueryMixin
from research._local_rag_pkg.vectors import (
    _DOC_ID_BATCH_SIZE as _DOC_ID_BATCH_SIZE,
)
from research._local_rag_pkg.vectors import (
    _FLOAT32_ARRAY_OK as _FLOAT32_ARRAY_OK,
)
from research._local_rag_pkg.vectors import (
    _FTS_TOKEN_RE as _FTS_TOKEN_RE,
)
from research._local_rag_pkg.vectors import (
    _IS_BIG_ENDIAN as _IS_BIG_ENDIAN,
)
from research._local_rag_pkg.vectors import (
    _MD_HEADING_RE as _MD_HEADING_RE,
)
from research._local_rag_pkg.vectors import (
    _RRF_K as _RRF_K,
)
from research._local_rag_pkg.vectors import (
    _SECTION_HEADING_RE as _SECTION_HEADING_RE,
)
from research._local_rag_pkg.vectors import (
    _STOP_WORDS as _STOP_WORDS,
)
from research._local_rag_pkg.vectors import (
    _VECTOR_BATCH_SIZE as _VECTOR_BATCH_SIZE,
)
from research._local_rag_pkg.vectors import (
    DEFAULT_CHUNK_OVERLAP as DEFAULT_CHUNK_OVERLAP,
)
from research._local_rag_pkg.vectors import (
    DEFAULT_CHUNK_SIZE as DEFAULT_CHUNK_SIZE,
)
from research._local_rag_pkg.vectors import (
    DEFAULT_RAG_CHAR_BUDGET as DEFAULT_RAG_CHAR_BUDGET,
)
from research._local_rag_pkg.vectors import (
    DEFAULT_TOP_K as DEFAULT_TOP_K,
)
from research._local_rag_pkg.vectors import (
    DEFAULT_VECTOR_CACHE_MAX_BYTES as DEFAULT_VECTOR_CACHE_MAX_BYTES,
)
from research._local_rag_pkg.vectors import (
    ChunkDraft as ChunkDraft,
)
from research._local_rag_pkg.vectors import (
    EmbedFn as EmbedFn,
)
from research._local_rag_pkg.vectors import (
    _build_numpy_matrix_from_arrays as _build_numpy_matrix_from_arrays,
)
from research._local_rag_pkg.vectors import (
    _build_safe_fts5_query as _build_safe_fts5_query,
)
from research._local_rag_pkg.vectors import (
    _build_unit_numpy_row as _build_unit_numpy_row,
)
from research._local_rag_pkg.vectors import (
    _build_unit_vector_array as _build_unit_vector_array,
)
from research._local_rag_pkg.vectors import (
    _CachedDocVectors as _CachedDocVectors,
)
from research._local_rag_pkg.vectors import (
    _compute_embeddings_in_batches as _compute_embeddings_in_batches,
)
from research._local_rag_pkg.vectors import (
    _cosine_similarity as _cosine_similarity,
)
from research._local_rag_pkg.vectors import (
    _detect_heading as _detect_heading,
)
from research._local_rag_pkg.vectors import (
    _dot_product as _dot_product,
)
from research._local_rag_pkg.vectors import (
    _dot_product_fallback as _dot_product_fallback,
)
from research._local_rag_pkg.vectors import (
    _find_split_point as _find_split_point,
)
from research._local_rag_pkg.vectors import (
    _is_vectorized_numpy as _is_vectorized_numpy,
)
from research._local_rag_pkg.vectors import (
    _log as _log,
)
from research._local_rag_pkg.vectors import (
    _np as _np,
)
from research._local_rag_pkg.vectors import (
    _pack_vector as _pack_vector,
)
from research._local_rag_pkg.vectors import (
    _prepare_batch_embed_fn as _prepare_batch_embed_fn,
)
from research._local_rag_pkg.vectors import (
    _prepare_query_unit_vector as _prepare_query_unit_vector,
)
from research._local_rag_pkg.vectors import (
    _resolve_active_embed_model as _resolve_active_embed_model,
)
from research._local_rag_pkg.vectors import (
    _score_vector_blob as _score_vector_blob,
)
from research._local_rag_pkg.vectors import (
    _unpack_vector_array as _unpack_vector_array,
)
from research._local_rag_pkg.vectors import (
    _vector_norm as _vector_norm,
)
from research._local_rag_pkg.vectors import (
    chunk_document_text as chunk_document_text,
)
from research._local_rag_pkg.vectors import (
    get_rag_db_path as get_rag_db_path,
)
from research._local_rag_pkg.vectors import (
    sanitize_and_envelope_passages as sanitize_and_envelope_passages,
)
from research.data_verifier import DataVerifier as DataVerifier
from research.ingest import wrap_untrusted_envelope as wrap_untrusted_envelope


class LocalRAGStore(_LocalRAGQueryMixin, _LocalRAGIngestMixin):
    """Persistent local SQLite FTS5 + dense vector RAG store."""


_enable_facade_sync(
    __name__,
    (_rag_vectors, _rag_ingest, _rag_query),
    live_attrs={"_np": _rag_vectors},
)
