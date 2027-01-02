"""HUGUR Structural Workspace Knowledge Graph Bridge.

Compatibility facade re-exporting public and internal symbols from
``research._graph_bridge_pkg``.
"""

from __future__ import annotations

from research._facade_utils import enable_facade_patch_propagation
from research._graph_bridge_pkg import (
    builder as _builder,
)
from research._graph_bridge_pkg import (
    extractors as _extractors,
)
from research._graph_bridge_pkg import (
    query_watcher as _query_watcher,
)
from research._graph_bridge_pkg import (
    search_index as _search_index,
)
from research._graph_bridge_pkg.extractors import (  # noqa: F401
    _BUILTIN_NOISE_LABELS,
    _CODE_EXTS,
    _DELTA_COMPACT_MAX_BYTES,
    _DELTA_COMPACT_MAX_ENTRIES,
    _EXCLUDED_DIRS,
    _MAX_PARSE_WORKERS,
    _PARALLEL_PYTHON_THRESHOLD,
    _RELATIONAL_INTENT_VERBS,
    _SECRET_FILENAMES,
    _STAT_CACHE_SAFETY_WINDOW_NS,
    DEFAULT_MAX_GRAPH_BYTES,
    HARD_MAX_GRAPH_BYTES,
    AffectedReport,
    GraphBuildReport,
    GraphQueryPack,
    _atomic_write_json,
    _edge_topo_hash,
    _extract_generic_file_text,
    _extract_python_batch_worker,
    _extract_python_file_ast,
    _max_graph_bytes_limit,
    _node_topo_hash,
    _nx,
    _partition_python_tasks,
    _topology_hash,
    _unique_ngrams,
    _walk_order_key,
)
from research._graph_bridge_pkg.query_watcher import (
    WorkspaceGraphBridge,
    WorkspaceGraphWatcher,
)

__all__ = [
    "DEFAULT_MAX_GRAPH_BYTES",
    "HARD_MAX_GRAPH_BYTES",
    "AffectedReport",
    "GraphBuildReport",
    "GraphQueryPack",
    "WorkspaceGraphBridge",
    "WorkspaceGraphWatcher",
]

enable_facade_patch_propagation(
    __name__,
    (_extractors, _search_index, _builder, _query_watcher),
)
