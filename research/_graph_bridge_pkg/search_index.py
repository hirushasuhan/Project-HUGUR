"""Search index, n-gram warmup, and delta application base for WorkspaceGraphBridge."""

from __future__ import annotations

import bisect
import logging
import threading
import time
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from research import ingest
from research._graph_bridge_pkg.extractors import (
    _SECRET_FILENAMES,
    _edge_topo_hash,
    _node_topo_hash,
    _unique_ngrams,
    _walk_order_key,
)
from research.memory_reflector import ReflectionStore

_log = logging.getLogger("research.graph_bridge")


class _GraphBridgeSearchBase:
    """In-memory graph state, search/n-gram indexes, and incremental delta engine."""

    def _load_existing(self) -> None:
        raise NotImplementedError

    def __init__(self, workspace_path: Path) -> None:
        self.root = Path(workspace_path).resolve()
        if ingest._is_symlink_or_reparse(str(self.root)):
            raise ValueError(
                "Workspace root cannot be a symlink or reparse point (T49)."
            )
        self.storage_dir = (self.root / ".hugur" / "graphify").resolve()
        self.graph_path = self.storage_dir / "graph.json"
        self.cache_path = self.storage_dir / "file_cache.json"
        self.partition_cache_path = self.storage_dir / "partition_cache.json"
        self.delta_path = self.storage_dir / "delta.jsonl"
        self.reflector = ReflectionStore(self.storage_dir)

        self._lock = threading.RLock()
        self._io_lock = threading.Lock()
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: list[dict[str, Any]] = []
        self.adj_out: dict[str, list[tuple[str, str]]] = defaultdict(list)
        self.adj_in: dict[str, list[tuple[str, str]]] = defaultdict(list)
        self.communities: dict[str, int] = {}
        self._file_cache: dict[str, Any] = {}
        self._file_cache_loaded: bool = False

        # In-memory search indexes for O(candidates) query_context
        self._exact_label: dict[str, set[str]] = {}
        self._symbol_index: dict[str, set[str]] = {}
        self._node_symbol_key: dict[str, str] = {}
        self._nodes_by_source_file: dict[str, set[str]] = {}
        self._label_bigrams: dict[str, set[str]] = {}
        self._label_trigrams: dict[str, set[str]] = {}
        self._path_bigrams: dict[str, set[str]] = {}
        self._path_trigrams: dict[str, set[str]] = {}
        self._node_search_meta: dict[str, tuple[str, str, bool]] = {}
        self._ngram_indexes_built: bool = False
        self._search_index_gen: int = 0
        self._ngram_warmup_in_flight: bool = False
        self._ngram_warmup_thread: threading.Thread | None = None

        # Per-file incremental resolution & reverse dependency state
        self._file_nodes: dict[str, list[str]] = {}
        self._node_order: dict[str, tuple[tuple[tuple[int, str], ...], int]] = {}
        self._file_resolved_edges: dict[str, list[dict[str, Any]]] = {}
        self._file_edge_spans: dict[str, tuple[int, int]] = {}
        self._ordered_files: list[str] = []
        self._ordered_file_keys: list[tuple[tuple[int, str], ...]] = []
        self._by_label: dict[str, list[str]] = {}
        self._stem_files: dict[str, list[str]] = {}
        self._sym_dependents: dict[str, set[str]] = {}
        self._mod_dependents: dict[str, set[str]] = {}
        self._direct_dependents: dict[str, set[str]] = {}
        self._file_sym_refs: dict[str, set[str]] = {}
        self._file_mod_refs: dict[str, set[str]] = {}
        self._file_direct_refs: dict[str, set[str]] = {}
        self._topo_acc_value: int = 0
        self._topo_acc_dirty: bool = False
        self._last_topo_hash: str = ""
        self._incremental_ready: bool = False
        self._secret_file_cache: dict[str, bool] = {}

        # Non-blocking delta persistence & compaction state
        self._persist_gen: int = 0
        self._persist_target_gen: int = 0
        self._pending_partition_to_write: tuple[str, dict[str, int]] | None = None
        self._delta_entries: int = 0
        self._delta_bytes: int = 0
        self._compact_thread: threading.Thread | None = None

        self._load_existing()

    @property
    def _topo_acc(self) -> int:
        if self._topo_acc_dirty:
            acc = 0
            for nid in self.nodes:
                acc ^= _node_topo_hash(nid)
            for ed in self.edges:
                acc ^= _edge_topo_hash(ed["source"], ed["target"], ed["relation"])
            self._topo_acc_value = acc
            self._topo_acc_dirty = False
        return self._topo_acc_value

    @_topo_acc.setter
    def _topo_acc(self, value: int) -> None:
        self._topo_acc_value = value
        self._topo_acc_dirty = False

    def _is_secret_rel_cached(self, rel: str, name: str) -> bool:
        cached = self._secret_file_cache.get(rel)
        if cached is not None:
            return cached
        is_sec = bool(name.lower() in _SECRET_FILENAMES or ingest.is_secret_file(rel))
        self._secret_file_cache[rel] = is_sec
        return is_sec

    def _safe_rel_path(self, candidate: Path) -> str | None:
        if ingest._is_symlink_or_reparse(str(candidate)):
            return None
        try:
            resolved = candidate.resolve()
        except OSError:
            return None
        if not resolved.is_relative_to(self.root):
            return None
        rel = resolved.relative_to(self.root).as_posix()
        if self._is_secret_rel_cached(rel, candidate.name):
            return None
        return rel

    # --- In-memory search index maintenance ---

    def _clear_search_indexes(self) -> None:
        self._exact_label.clear()
        self._symbol_index.clear()
        self._node_symbol_key.clear()
        self._nodes_by_source_file.clear()
        self._label_bigrams.clear()
        self._label_trigrams.clear()
        self._path_bigrams.clear()
        self._path_trigrams.clear()
        self._node_search_meta.clear()
        self._ngram_indexes_built = False
        self._search_index_gen += 1

    def _add_label_ngrams(self, nid: str, lbl_low: str) -> None:
        lbl_bi = self._label_bigrams
        for bg in _unique_ngrams(lbl_low, 2):
            b = lbl_bi.get(bg)
            if b is None:
                lbl_bi[bg] = {nid}
            else:
                b.add(nid)
        lbl_tri = self._label_trigrams
        for tg in _unique_ngrams(lbl_low, 3):
            b = lbl_tri.get(tg)
            if b is None:
                lbl_tri[tg] = {nid}
            else:
                b.add(nid)

    def _remove_label_ngrams(self, nid: str, lbl_low: str) -> None:
        lbl_bi = self._label_bigrams
        for bg in _unique_ngrams(lbl_low, 2):
            b = lbl_bi.get(bg)
            if b is not None:
                b.discard(nid)
                if not b:
                    lbl_bi.pop(bg, None)
        lbl_tri = self._label_trigrams
        for tg in _unique_ngrams(lbl_low, 3):
            b = lbl_tri.get(tg)
            if b is not None:
                b.discard(nid)
                if not b:
                    lbl_tri.pop(tg, None)

    def _add_path_ngrams(self, sf_low: str) -> None:
        path_bi = self._path_bigrams
        for bg in _unique_ngrams(sf_low, 2):
            b = path_bi.get(bg)
            if b is None:
                path_bi[bg] = {sf_low}
            else:
                b.add(sf_low)
        path_tri = self._path_trigrams
        for tg in _unique_ngrams(sf_low, 3):
            b = path_tri.get(tg)
            if b is None:
                path_tri[tg] = {sf_low}
            else:
                b.add(sf_low)

    def _remove_path_ngrams(self, sf_low: str) -> None:
        path_bi = self._path_bigrams
        for bg in _unique_ngrams(sf_low, 2):
            b = path_bi.get(bg)
            if b is not None:
                b.discard(sf_low)
                if not b:
                    path_bi.pop(bg, None)
        path_tri = self._path_trigrams
        for tg in _unique_ngrams(sf_low, 3):
            b = path_tri.get(tg)
            if b is not None:
                b.discard(sf_low)
                if not b:
                    path_tri.pop(tg, None)

    def _index_node_search(self, nid: str, nd: dict[str, Any]) -> None:
        raw_lbl = str(nd.get("label") or "")
        lbl_low = raw_lbl.lower()
        sf_low = str(nd.get("source_file") or "").lower()
        is_doc = nd.get("kind") == "doc_section"
        lbl_stripped = raw_lbl.strip()
        sym_key = (
            lbl_stripped.lower() if (not is_doc and len(lbl_stripped) >= 3) else ""
        )
        meta = (lbl_low, sf_low, is_doc)
        prev = self._node_search_meta.get(nid)
        if prev == meta and self._node_symbol_key.get(nid, "") == sym_key:
            return
        if prev is not None:
            self._unindex_node_search(nid)
        self._search_index_gen += 1
        self._node_search_meta[nid] = meta
        if sym_key:
            self._node_symbol_key[nid] = sym_key
            sym_bucket = self._symbol_index.get(sym_key)
            if sym_bucket is None:
                self._symbol_index[sym_key] = {nid}
            else:
                sym_bucket.add(nid)
        if lbl_low:
            bucket = self._exact_label.get(lbl_low)
            if bucket is None:
                self._exact_label[lbl_low] = {nid}
            else:
                bucket.add(nid)
        sf_added = False
        if sf_low:
            sf_bucket = self._nodes_by_source_file.get(sf_low)
            if sf_bucket is None:
                self._nodes_by_source_file[sf_low] = {nid}
                sf_added = True
            else:
                sf_bucket.add(nid)
        if self._ngram_indexes_built:
            if lbl_low:
                self._add_label_ngrams(nid, lbl_low)
            if sf_added:
                self._add_path_ngrams(sf_low)

    def _unindex_node_search(self, nid: str) -> None:
        prev = self._node_search_meta.pop(nid, None)
        sym_key = self._node_symbol_key.pop(nid, "")
        if sym_key:
            sym_bucket = self._symbol_index.get(sym_key)
            if sym_bucket is not None:
                sym_bucket.discard(nid)
                if not sym_bucket:
                    self._symbol_index.pop(sym_key, None)
        if prev is None:
            if sym_key:
                self._search_index_gen += 1
            return
        self._search_index_gen += 1
        lbl_low, sf_low, _is_doc = prev
        if lbl_low:
            bucket = self._exact_label.get(lbl_low)
            if bucket is not None:
                bucket.discard(nid)
                if not bucket:
                    self._exact_label.pop(lbl_low, None)
        sf_removed = False
        if sf_low:
            sf_bucket = self._nodes_by_source_file.get(sf_low)
            if sf_bucket is not None:
                sf_bucket.discard(nid)
                if not sf_bucket:
                    self._nodes_by_source_file.pop(sf_low, None)
                    sf_removed = True
        if self._ngram_indexes_built:
            if lbl_low:
                self._remove_label_ngrams(nid, lbl_low)
            if sf_removed:
                self._remove_path_ngrams(sf_low)

    def _rebuild_search_indexes(self) -> None:
        self._clear_search_indexes()
        for nid, nd in self.nodes.items():
            self._index_node_search(nid, nd)

    @staticmethod
    def _build_ngram_dicts_from_snapshot(
        exact_label_snap: list[tuple[str, tuple[str, ...]]],
        source_files_snap: list[str],
    ) -> tuple[
        dict[str, set[str]],
        dict[str, set[str]],
        dict[str, set[str]],
        dict[str, set[str]],
    ]:
        lbl_bi: dict[str, set[str]] = {}
        lbl_tri: dict[str, set[str]] = {}
        path_bi: dict[str, set[str]] = {}
        path_tri: dict[str, set[str]] = {}

        for lbl_low, nids in exact_label_snap:
            if not nids:
                continue
            for tg in _unique_ngrams(lbl_low, 3):
                b = lbl_tri.get(tg)
                if b is None:
                    lbl_tri[tg] = set(nids)
                else:
                    b.update(nids)
            for bg in _unique_ngrams(lbl_low, 2):
                b = lbl_bi.get(bg)
                if b is None:
                    lbl_bi[bg] = set(nids)
                else:
                    b.update(nids)

        for sf_low in source_files_snap:
            for tg in _unique_ngrams(sf_low, 3):
                b = path_tri.get(tg)
                if b is None:
                    path_tri[tg] = {sf_low}
                else:
                    b.add(sf_low)
            for bg in _unique_ngrams(sf_low, 2):
                b = path_bi.get(bg)
                if b is None:
                    path_bi[bg] = {sf_low}
                else:
                    b.add(sf_low)

        return lbl_bi, lbl_tri, path_bi, path_tri

    def _schedule_ngram_warmup(self) -> None:
        """Starts a single-flight daemon thread to warm n-gram indexes off-lock."""
        with self._lock:
            if (
                self._ngram_indexes_built
                or self._ngram_warmup_in_flight
                or not self.nodes
            ):
                return
            self._ngram_warmup_in_flight = True
            t = threading.Thread(
                target=self._warm_ngram_indexes_worker,
                daemon=True,
                name="hugur_graph_ngram_warmup",
            )
            self._ngram_warmup_thread = t
            try:
                t.start()
            except Exception:
                self._ngram_warmup_in_flight = False
                if self._ngram_warmup_thread is t:
                    self._ngram_warmup_thread = None

    def _warm_ngram_indexes_worker(self) -> None:
        current = threading.current_thread()
        try:
            with self._lock:
                if self._ngram_indexes_built or not self.nodes:
                    return
                if len(self._node_search_meta) != len(self.nodes):
                    self._rebuild_search_indexes()
                gen = self._search_index_gen
                exact_label_snap = [
                    (lbl_low, tuple(nids))
                    for lbl_low, nids in self._exact_label.items()
                ]
                source_files_snap = list(self._nodes_by_source_file.keys())

            lbl_bi, lbl_tri, path_bi, path_tri = self._build_ngram_dicts_from_snapshot(
                exact_label_snap, source_files_snap
            )

            with self._lock:
                if self._search_index_gen == gen and not self._ngram_indexes_built:
                    self._label_bigrams = lbl_bi
                    self._label_trigrams = lbl_tri
                    self._path_bigrams = path_bi
                    self._path_trigrams = path_tri
                    self._ngram_indexes_built = True
        finally:
            with self._lock:
                self._ngram_warmup_in_flight = False
                if self._ngram_warmup_thread is current:
                    self._ngram_warmup_thread = None

    def wait_for_ngram_warmup(self, timeout: float = 5.0) -> bool:
        """Waits for any in-flight background n-gram warmup thread to finish."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        cur_thread = threading.current_thread()
        while True:
            with self._lock:
                t = self._ngram_warmup_thread
            if t is None or t is cur_thread or not t.is_alive():
                with self._lock:
                    return self._ngram_indexes_built
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                with self._lock:
                    return self._ngram_indexes_built
            t.join(timeout=remaining)

    def _ensure_ngram_indexes(self) -> None:
        if len(self._node_search_meta) != len(self.nodes):
            self._rebuild_search_indexes()
        if self._ngram_indexes_built:
            return
        exact_label_snap = [
            (lbl_low, tuple(nids)) for lbl_low, nids in self._exact_label.items()
        ]
        source_files_snap = list(self._nodes_by_source_file.keys())
        lbl_bi, lbl_tri, path_bi, path_tri = self._build_ngram_dicts_from_snapshot(
            exact_label_snap, source_files_snap
        )
        self._label_bigrams = lbl_bi
        self._label_trigrams = lbl_tri
        self._path_bigrams = path_bi
        self._path_trigrams = path_tri
        self._ngram_indexes_built = True

    @staticmethod
    def _ngram_candidates(
        bigrams: dict[str, set[str]],
        trigrams: dict[str, set[str]],
        term: str,
    ) -> set[str] | None:
        tlen = len(term)
        if tlen < 2:
            return None
        if tlen == 2:
            return bigrams.get(term)
        if tlen == 3:
            return trigrams.get(term)
        tris = _unique_ngrams(term, 3)
        postings: list[set[str]] = []
        for tg in tris:
            p = trigrams.get(tg)
            if not p:
                return None
            postings.append(p)
        if len(postings) == 1:
            return postings[0]
        postings.sort(key=len)
        cand = set(postings[0])
        for p in postings[1:]:
            cand.intersection_update(p)
            if not cand:
                return None
        return cand

    # --- Incremental resolution & reverse dependency maintenance ---

    def _reset_incremental_state(self) -> None:
        self._file_nodes.clear()
        self._node_order.clear()
        self._file_resolved_edges.clear()
        self._file_edge_spans.clear()
        self._ordered_files.clear()
        self._ordered_file_keys.clear()
        self._by_label.clear()
        self._stem_files.clear()
        self._sym_dependents.clear()
        self._mod_dependents.clear()
        self._direct_dependents.clear()
        self._file_sym_refs.clear()
        self._file_mod_refs.clear()
        self._file_direct_refs.clear()
        self._topo_acc_value = 0
        self._topo_acc_dirty = False
        self._last_topo_hash = ""
        self._incremental_ready = False

    def _update_file_raw_edge_refs(
        self, rel: str, raw_edges: Sequence[dict[str, Any]] | None
    ) -> None:
        old_syms = self._file_sym_refs.pop(rel, None)
        if old_syms:
            for s in old_syms:
                b = self._sym_dependents.get(s)
                if b is not None:
                    b.discard(rel)
                    if not b:
                        self._sym_dependents.pop(s, None)
        old_mods = self._file_mod_refs.pop(rel, None)
        if old_mods:
            for m in old_mods:
                b = self._mod_dependents.get(m)
                if b is not None:
                    b.discard(rel)
                    if not b:
                        self._mod_dependents.pop(m, None)
        old_direct = self._file_direct_refs.pop(rel, None)
        if old_direct:
            for d in old_direct:
                b = self._direct_dependents.get(d)
                if b is not None:
                    b.discard(rel)
                    if not b:
                        self._direct_dependents.pop(d, None)

        if not raw_edges:
            return
        new_syms: set[str] = set()
        new_mods: set[str] = set()
        new_direct: set[str] = set()
        for ed in raw_edges:
            tgt = ed["target"]
            if tgt.startswith("sym::"):
                tname = str(ed.get("target_name") or tgt[5:]).lower()
                new_syms.add(tname)
            elif tgt.startswith("mod::"):
                mname = (
                    str(ed.get("target_name") or tgt[5:])
                    .lstrip("./")
                    .replace("/", ".")
                    .lower()
                )
                stem = mname.split(".")[-1]
                new_mods.add(mname)
                new_mods.add(stem)
            else:
                new_direct.add(tgt)
        if new_syms:
            self._file_sym_refs[rel] = new_syms
            for s in new_syms:
                self._sym_dependents.setdefault(s, set()).add(rel)
        if new_mods:
            self._file_mod_refs[rel] = new_mods
            for m in new_mods:
                self._mod_dependents.setdefault(m, set()).add(rel)
        if new_direct:
            self._file_direct_refs[rel] = new_direct
            for d in new_direct:
                self._direct_dependents.setdefault(d, set()).add(rel)

    def _resolve_file_edges(
        self, raw_edges: Sequence[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        resolved: list[dict[str, Any]] = []
        edge_dedup: set[tuple[str, str, str]] = set()
        by_label = self._by_label
        stem_files = self._stem_files
        all_nodes = self.nodes
        for ed in raw_edges:
            src = ed["source"]
            tgt = ed["target"]
            rel_kind = ed["relation"]
            conf = ed.get("confidence", "EXTRACTED")
            if tgt.startswith("sym::"):
                tname = str(ed.get("target_name") or tgt[5:]).lower()
                hits = [h for h in by_label.get(tname, ()) if h != src]
                if not hits:
                    continue
                for h in hits[:3]:
                    key = (src, h, rel_kind)
                    if key not in edge_dedup:
                        edge_dedup.add(key)
                        resolved.append(
                            {
                                "source": src,
                                "target": h,
                                "relation": rel_kind,
                                "confidence": conf if len(hits) == 1 else "AMBIGUOUS",
                            }
                        )
            elif tgt.startswith("mod::"):
                mname = (
                    str(ed.get("target_name") or tgt[5:])
                    .lstrip("./")
                    .replace("/", ".")
                    .lower()
                )
                stem = mname.split(".")[-1]
                m_hits = stem_files.get(mname)
                hit_file: str | None
                if m_hits:
                    hit_file = m_hits[-1]
                else:
                    s_hits = stem_files.get(stem)
                    hit_file = s_hits[-1] if s_hits else None
                if hit_file and hit_file != src:
                    key = (src, hit_file, rel_kind)
                    if key not in edge_dedup:
                        edge_dedup.add(key)
                        resolved.append(
                            {
                                "source": src,
                                "target": hit_file,
                                "relation": rel_kind,
                                "confidence": conf,
                            }
                        )
            elif tgt in all_nodes:
                key = (src, tgt, rel_kind)
                if key not in edge_dedup:
                    edge_dedup.add(key)
                    resolved.append(
                        {
                            "source": src,
                            "target": tgt,
                            "relation": rel_kind,
                            "confidence": conf,
                        }
                    )
        return resolved

    def _build_full_from_cache(self, cache: dict[str, Any]) -> None:
        """Rebuilds all graph structures, search indexes, and incremental maps from file_cache."""
        self._reset_incremental_state()
        self._clear_search_indexes()
        self.nodes = {}
        self.edges = []
        self.adj_out = defaultdict(list)
        self.adj_in = defaultdict(list)

        ordered_rels = sorted(cache.keys(), key=_walk_order_key)
        self._ordered_files = ordered_rels
        self._ordered_file_keys = [_walk_order_key(r) for r in ordered_rels]

        for rel, wk in zip(ordered_rels, self._ordered_file_keys, strict=True):
            entry = cache[rel]
            file_node_map: dict[str, dict[str, Any]] = {}
            for nd in entry.get("nodes") or ():
                file_node_map[nd["id"]] = nd
            f_nids: list[str] = []
            for idx, (nid, nd) in enumerate(file_node_map.items()):
                self.nodes[nid] = nd
                f_nids.append(nid)
                self._node_order[nid] = (wk, idx)
                self._index_node_search(nid, nd)
                lbl = str(nd.get("label") or "")
                kind = nd.get("kind")
                if lbl and kind != "file":
                    self._by_label.setdefault(lbl.lower(), []).append(nid)
                elif kind == "file":
                    sf = str(nd.get("source_file") or "")
                    stem_k = Path(sf).stem.lower()
                    dot_k = sf.replace("/", ".").removesuffix(".py").lower()
                    self._stem_files.setdefault(stem_k, []).append(nid)
                    if dot_k != stem_k:
                        self._stem_files.setdefault(dot_k, []).append(nid)
            self._file_nodes[rel] = f_nids
            self._update_file_raw_edge_refs(rel, entry.get("edges") or ())

        cursor = 0
        for rel in ordered_rels:
            raw_edges = cache[rel].get("edges") or ()
            resolved = self._resolve_file_edges(raw_edges)
            self._file_resolved_edges[rel] = resolved
            self._file_edge_spans[rel] = (cursor, cursor + len(resolved))
            cursor += len(resolved)
            self.edges.extend(resolved)
            for ed in resolved:
                u, v, r = ed["source"], ed["target"], ed["relation"]
                self.adj_out[u].append((v, r))
                self.adj_in[v].append((u, r))

        self._topo_acc_value = 0
        self._topo_acc_dirty = True
        self._file_cache = dict(cache)
        self._file_cache_loaded = True
        self._incremental_ready = True

    def _apply_delta_updates(
        self, upserts: dict[str, dict[str, Any]], deletes: set[str]
    ) -> None:
        """Patches nodes, edges, adjacency, search indexes, and XOR topology hash in place."""
        dirty_labels: set[str] = set()
        dirty_stems: set[str] = set()
        dirty_direct_nodes: set[str] = set()
        files_to_reresolve: set[str] = set()

        touched_files = set(deletes) | set(upserts.keys())

        # Phase 1: Remove old nodes and raw-edge references for touched files
        for rel in touched_files:
            self._update_file_raw_edge_refs(rel, None)
            old_nids = self._file_nodes.pop(rel, ())
            for nid in old_nids:
                old_nd = self.nodes.pop(nid, None)
                if old_nd is None:
                    continue
                if not self._topo_acc_dirty:
                    self._topo_acc_value ^= _node_topo_hash(nid)
                self._unindex_node_search(nid)
                self._node_order.pop(nid, None)
                dirty_direct_nodes.add(nid)
                lbl = str(old_nd.get("label") or "")
                kind = old_nd.get("kind")
                if lbl and kind != "file":
                    lbl_low = lbl.lower()
                    bucket = self._by_label.get(lbl_low)
                    if bucket is not None:
                        try:
                            bucket.remove(nid)
                        except ValueError:
                            pass
                        dirty_labels.add(lbl_low)
                elif kind == "file":
                    sf = str(old_nd.get("source_file") or "")
                    stem_k = Path(sf).stem.lower()
                    dot_k = sf.replace("/", ".").removesuffix(".py").lower()
                    for sk in (stem_k, dot_k):
                        bucket = self._stem_files.get(sk)
                        if bucket is not None:
                            try:
                                bucket.remove(nid)
                            except ValueError:
                                pass
                            dirty_stems.add(sk)
            if rel in deletes:
                files_to_reresolve.add(rel)
                self._file_cache.pop(rel, None)

        # Phase 2: Insert new nodes and raw-edge references for upserted files
        for rel, entry in upserts.items():
            self._file_cache[rel] = entry
            wk = _walk_order_key(rel)
            if rel not in self._file_edge_spans:
                pos = bisect.bisect_left(self._ordered_file_keys, wk)
                if pos >= len(self._ordered_files) or self._ordered_files[pos] != rel:
                    self._ordered_files.insert(pos, rel)
                    self._ordered_file_keys.insert(pos, wk)

            file_node_map: dict[str, dict[str, Any]] = {}
            for nd in entry.get("nodes") or ():
                file_node_map[nd["id"]] = nd
            f_nids: list[str] = []
            for idx, (nid, nd) in enumerate(file_node_map.items()):
                self.nodes[nid] = nd
                f_nids.append(nid)
                self._node_order[nid] = (wk, idx)
                if not self._topo_acc_dirty:
                    self._topo_acc_value ^= _node_topo_hash(nid)
                self._index_node_search(nid, nd)
                dirty_direct_nodes.add(nid)
                lbl = str(nd.get("label") or "")
                kind = nd.get("kind")
                if lbl and kind != "file":
                    lbl_low = lbl.lower()
                    self._by_label.setdefault(lbl_low, []).append(nid)
                    dirty_labels.add(lbl_low)
                elif kind == "file":
                    sf = str(nd.get("source_file") or "")
                    stem_k = Path(sf).stem.lower()
                    dot_k = sf.replace("/", ".").removesuffix(".py").lower()
                    self._stem_files.setdefault(stem_k, []).append(nid)
                    dirty_stems.add(stem_k)
                    if dot_k != stem_k:
                        self._stem_files.setdefault(dot_k, []).append(nid)
                        dirty_stems.add(dot_k)
            self._file_nodes[rel] = f_nids
            self._update_file_raw_edge_refs(rel, entry.get("edges") or ())
            files_to_reresolve.add(rel)

        # Phase 3: Re-sort dirty symbol/stem buckets and collect dependent files
        for lbl_low in dirty_labels:
            bucket = self._by_label.get(lbl_low)
            if bucket:
                if len(bucket) > 1:
                    bucket.sort(key=self._node_order.__getitem__)
            else:
                self._by_label.pop(lbl_low, None)
            deps = self._sym_dependents.get(lbl_low)
            if deps:
                files_to_reresolve.update(deps)

        for sk in dirty_stems:
            bucket = self._stem_files.get(sk)
            if bucket:
                if len(bucket) > 1:
                    bucket.sort(key=self._node_order.__getitem__)
            else:
                self._stem_files.pop(sk, None)
            deps = self._mod_dependents.get(sk)
            if deps:
                files_to_reresolve.update(deps)

        for nid in dirty_direct_nodes:
            deps = self._direct_dependents.get(nid)
            if deps:
                files_to_reresolve.update(deps)

        # Phase 4: Re-resolve affected files and patch edges, adj_out, adj_in, _topo_acc
        ordered_reresolve = sorted(files_to_reresolve, key=_walk_order_key)
        touched_in_targets: set[str] = set()
        span_changes: list[tuple[str, list[dict[str, Any]]]] = []

        for rel in ordered_reresolve:
            old_edges = self._file_resolved_edges.get(rel, [])
            is_deleted = rel in deletes or rel not in self._file_cache
            if is_deleted:
                new_edges: list[dict[str, Any]] = []
                self._file_resolved_edges.pop(rel, None)
            else:
                new_edges = self._resolve_file_edges(
                    self._file_cache[rel].get("edges") or ()
                )
                self._file_resolved_edges[rel] = new_edges

            if (
                old_edges == new_edges
                and not is_deleted
                and rel in self._file_edge_spans
            ):
                continue

            for ed in old_edges:
                u, v, r = ed["source"], ed["target"], ed["relation"]
                if not self._topo_acc_dirty:
                    self._topo_acc_value ^= _edge_topo_hash(u, v, r)
                self.adj_out.pop(u, None)
                in_list = self.adj_in.get(v)
                if in_list:
                    try:
                        in_list.remove((u, r))
                    except ValueError:
                        pass
                    if not in_list:
                        self.adj_in.pop(v, None)

            for ed in new_edges:
                u, v, r = ed["source"], ed["target"], ed["relation"]
                if not self._topo_acc_dirty:
                    self._topo_acc_value ^= _edge_topo_hash(u, v, r)
                self.adj_out[u].append((v, r))
                self.adj_in[v].append((u, r))
                touched_in_targets.add(v)

            span_changes.append((rel, new_edges))

        if span_changes or deletes:
            # Map file -> index in _ordered_files for reverse-order in-place splicing
            pos_map = {f: i for i, f in enumerate(self._ordered_files)}
            earliest_idx = len(self._ordered_files)
            for rel, new_edges in reversed(span_changes):
                file_idx = pos_map.get(rel)
                if file_idx is not None and file_idx < earliest_idx:
                    earliest_idx = file_idx
                span = self._file_edge_spans.get(rel)
                if span is not None:
                    start, end = span
                    self.edges[start:end] = new_edges
                    self._file_edge_spans[rel] = (start, start + len(new_edges))
                else:
                    # Newly added file: locate start of next existing file in walk order
                    ins_pos = len(self.edges)
                    if file_idx is not None:
                        for nxt_idx in range(file_idx + 1, len(self._ordered_files)):
                            nxt_span = self._file_edge_spans.get(
                                self._ordered_files[nxt_idx]
                            )
                            if nxt_span is not None:
                                ins_pos = nxt_span[0]
                                break
                    self.edges[ins_pos:ins_pos] = new_edges
                    self._file_edge_spans[rel] = (ins_pos, ins_pos + len(new_edges))

            if deletes:
                for rel in sorted(deletes, key=_walk_order_key, reverse=True):
                    self._file_edge_spans.pop(rel, None)
                    del_idx = pos_map.get(rel)
                    if del_idx is not None:
                        if del_idx < earliest_idx:
                            earliest_idx = del_idx
                        del self._ordered_files[del_idx]
                        del self._ordered_file_keys[del_idx]

            # Recompute edge spans from earliest_idx forward
            if earliest_idx < len(self._ordered_files):
                if earliest_idx == 0:
                    cursor = 0
                else:
                    prev_span = self._file_edge_spans.get(
                        self._ordered_files[earliest_idx - 1]
                    )
                    if prev_span is None:
                        earliest_idx = 0
                        cursor = 0
                    else:
                        cursor = prev_span[1]
                for idx in range(earliest_idx, len(self._ordered_files)):
                    f = self._ordered_files[idx]
                    elen = len(self._file_resolved_edges.get(f, ()))
                    self._file_edge_spans[f] = (cursor, cursor + elen)
                    cursor += elen

        for v in touched_in_targets:
            in_list = self.adj_in.get(v)
            if in_list and len(in_list) > 1:
                in_list.sort(key=lambda item: self._node_order.get(item[0], ((), 0)))
