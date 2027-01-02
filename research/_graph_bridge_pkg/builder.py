"""Workspace scanning, indexing, snapshot persistence, and compaction for WorkspaceGraphBridge."""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import logging
import multiprocessing
import os
import pickle
import stat
import threading
import time
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from research import ingest, path_security
from research._graph_bridge_pkg.extractors import (
    _CODE_EXTS,
    _DELTA_COMPACT_MAX_BYTES,
    _DELTA_COMPACT_MAX_ENTRIES,
    _EXCLUDED_DIRS,
    _MAX_PARSE_WORKERS,
    _PARALLEL_PYTHON_THRESHOLD,
    _STAT_CACHE_SAFETY_WINDOW_NS,
    GraphBuildReport,
    _atomic_write_json,
    _extract_generic_file_text,
    _extract_python_batch_worker,
    _extract_python_file_ast,
    _max_graph_bytes_limit,
    _nx,
    _partition_python_tasks,
    _topology_hash,
)
from research._graph_bridge_pkg.search_index import _GraphBridgeSearchBase

_log = logging.getLogger("research.graph_bridge")


class _GraphBridgeBuildBase(_GraphBridgeSearchBase):
    """Workspace scanning, AST extraction, caching, snapshots, and delta journal."""

    def _scandir_workspace(
        self, max_files: int
    ) -> tuple[list[tuple[str, str, str, os.stat_result]], int]:
        """Walks workspace using os.scandir with directory-level symlink/reparse guards."""
        found: list[tuple[str, str, str, os.stat_result]] = []
        skipped_cnt = 0
        # Stack items: (abs_dir_path, rel_dir_posix)
        stack: list[tuple[str, str]] = [(str(self.root), "")]

        while stack and len(found) < max_files:
            cur_dir, rel_dir = stack.pop()
            try:
                with os.scandir(cur_dir) as it:
                    entries = list(it)
            except OSError:
                continue

            sub_dirs: list[tuple[str, str]] = []
            reg_files: list[os.DirEntry[str]] = []
            for entry in entries:
                name = entry.name
                try:
                    is_link = entry.is_symlink()
                except OSError:
                    skipped_cnt += 1
                    continue
                if is_link:
                    # Only count non-directory symlinks as skipped files if code ext
                    try:
                        if not entry.is_dir(follow_symlinks=False):
                            skipped_cnt += 1
                    except OSError:
                        skipped_cnt += 1
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    skipped_cnt += 1
                    continue
                if is_dir:
                    if (
                        name.lower() in _EXCLUDED_DIRS
                        or name.startswith(".")
                        or ingest.is_junk_dir(name)
                        or ingest._is_symlink_or_reparse(entry.path)
                    ):
                        continue
                    try:
                        if not Path(entry.path).resolve().is_relative_to(self.root):
                            continue
                    except OSError:
                        continue
                    child_rel = f"{rel_dir}/{name}" if rel_dir else name
                    sub_dirs.append((entry.path, child_rel))
                else:
                    reg_files.append(entry)

            reg_files.sort(key=lambda e: e.name)
            for entry in reg_files:
                if len(found) >= max_files:
                    break
                name = entry.name
                _, ext = os.path.splitext(name)
                suffix = ext.lower()
                if suffix not in _CODE_EXTS:
                    skipped_cnt += 1
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    skipped_cnt += 1
                    continue
                if path_security.stat_is_symlink_or_reparse(st):
                    skipped_cnt += 1
                    continue
                if not stat.S_ISREG(st.st_mode) or st.st_size > 512_000:
                    skipped_cnt += 1
                    continue
                rel = f"{rel_dir}/{name}" if rel_dir else name
                found.append((entry.path, rel, suffix, st))

            if len(found) < max_files and sub_dirs:
                sub_dirs.sort(key=lambda item: item[1], reverse=True)
                stack.extend(sub_dirs)

        return found, skipped_cnt

    def _extract_python_file(
        self, rel_path: str, text: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        return _extract_python_file_ast(rel_path, text)

    def _extract_generic_file(
        self, rel_path: str, text: str, lang: str = "text"
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        return _extract_generic_file_text(rel_path, text, lang=lang)

    def _load_file_cache_from_disk(self) -> dict[str, Any]:
        if self.cache_path.is_file() and not ingest._is_symlink_or_reparse(
            str(self.cache_path)
        ):
            try:
                loaded = json.loads(self.cache_path.read_text(encoding="utf-8"))
                return loaded if isinstance(loaded, dict) else {}
            except Exception:
                return {}
        return {}

    def _parse_python_tasks(
        self, pending_py_tasks: Sequence[tuple[str, str, int, int, str, str]]
    ) -> list[tuple[bool, list[dict[str, Any]], list[dict[str, Any]]]]:
        py_results: (
            list[tuple[bool, list[dict[str, Any]], list[dict[str, Any]]]] | None
        ) = None
        worker_count = min(_MAX_PARSE_WORKERS, os.cpu_count() or 1)
        is_daemon = bool(getattr(multiprocessing.current_process(), "daemon", False))
        if (
            len(pending_py_tasks) >= _PARALLEL_PYTHON_THRESHOLD
            and worker_count > 1
            and not is_daemon
        ):
            chunks = _partition_python_tasks(pending_py_tasks, worker_count * 2)
            try:
                ordered_results: list[
                    tuple[bool, list[dict[str, Any]], list[dict[str, Any]]] | None
                ] = [None] * len(pending_py_tasks)
                with concurrent.futures.ProcessPoolExecutor(
                    max_workers=worker_count
                ) as pool:
                    for chunk_out in pool.map(_extract_python_batch_worker, chunks):
                        for idx, is_clean, f_nodes, f_edges in chunk_out:
                            ordered_results[idx] = (is_clean, f_nodes, f_edges)
                py_results = [res for res in ordered_results if res is not None]
                if len(py_results) != len(pending_py_tasks):
                    py_results = None
            except (
                OSError,
                RuntimeError,
                EOFError,
                ImportError,
                ValueError,
                pickle.PicklingError,
                concurrent.futures.BrokenExecutor,
            ):
                py_results = None

        if py_results is None:
            py_results = []
            for rel, text, _mtime_ns, _size, _digest, suffix in pending_py_tasks:
                if ingest.scan_secret_content(text, file_path=rel) is not None:
                    py_results.append((False, [], []))
                    continue
                if suffix == ".py":
                    f_nodes, f_edges = self._extract_python_file(rel, text)
                else:
                    f_nodes, f_edges = self._extract_generic_file(
                        rel, text, lang=suffix.lstrip(".")
                    )
                py_results.append((True, f_nodes, f_edges))
        return py_results

    def ensure_index(
        self,
        incremental: bool = True,
        max_files: int = 1200,
        changed_paths: Sequence[str] | None = None,
    ) -> GraphBuildReport:
        """Builds or incrementally updates AST + doc graph with SHA-256 cache."""
        t0 = time.perf_counter()
        if not self.root.is_dir():
            raise FileNotFoundError(f"Workspace path not found: {self.root}")

        file_cache: dict[str, Any] = {}
        use_delta_path = False
        if incremental:
            with self._lock:
                if not self._file_cache_loaded:
                    self._file_cache = self._load_file_cache_from_disk()
                    self._file_cache_loaded = True
                if not self._incremental_ready and self._file_cache:
                    self._build_full_from_cache(self._file_cache)
                file_cache = dict(self._file_cache)
                use_delta_path = bool(self._incremental_ready and self.nodes)

        now_ns = time.time_ns()
        parsed_cnt = cached_cnt = skipped_cnt = 0
        upserts: dict[str, dict[str, Any]] = {}
        deletes: set[str] = set()
        stat_refreshed: dict[str, Any] = {}
        pending_py_tasks: list[tuple[str, str, int, int, str, str]] = []

        # Fast path when WorkspaceGraphWatcher provides exact changed paths
        if (
            incremental
            and use_delta_path
            and changed_paths is not None
            and len(file_cache) + len(changed_paths) <= max_files
        ):
            norm_changed: list[str] = []
            seen_norm: set[str] = set()
            for raw_p in changed_paths:
                if not raw_p:
                    continue
                cand = Path(raw_p)
                if cand.is_absolute():
                    try:
                        rel_str = cand.resolve().relative_to(self.root).as_posix()
                    except Exception as exc:
                        _log.debug(
                            "Skipping unresolvable changed path %r: %s", raw_p, exc
                        )
                        continue
                else:
                    rel_str = str(raw_p).replace("\\", "/").lstrip("./")
                if rel_str and rel_str not in seen_norm:
                    seen_norm.add(rel_str)
                    norm_changed.append(rel_str)

            for rel_hint in norm_changed:
                p = self.root / rel_hint
                suffix = p.suffix.lower()
                if suffix not in _CODE_EXTS:
                    if rel_hint in file_cache:
                        deletes.add(rel_hint)
                    skipped_cnt += 1
                    continue
                if not p.exists() and not p.is_symlink():
                    if rel_hint in file_cache:
                        deletes.add(rel_hint)
                    continue
                rel = self._safe_rel_path(p)
                if not rel:
                    if rel_hint in file_cache:
                        deletes.add(rel_hint)
                    skipped_cnt += 1
                    continue
                try:
                    st = os.lstat(p)
                except OSError:
                    if rel in file_cache:
                        deletes.add(rel)
                    skipped_cnt += 1
                    continue
                if not stat.S_ISREG(st.st_mode) or st.st_size > 512_000:
                    if rel in file_cache:
                        deletes.add(rel)
                    skipped_cnt += 1
                    continue

                cached = file_cache.get(rel)
                if (
                    isinstance(cached, dict)
                    and cached.get("secret_clean") is True
                    and cached.get("mtime_ns") == st.st_mtime_ns
                    and cached.get("size") == st.st_size
                    and (now_ns - st.st_mtime_ns) >= _STAT_CACHE_SAFETY_WINDOW_NS
                    and isinstance(cached.get("sha256"), str)
                ):
                    cached_cnt += 1
                    continue

                try:
                    raw_bytes = p.read_bytes()
                except OSError:
                    if rel in file_cache:
                        deletes.add(rel)
                    skipped_cnt += 1
                    continue
                if b"\x00" in raw_bytes or len(raw_bytes) > 512_000:
                    if rel in file_cache:
                        deletes.add(rel)
                    skipped_cnt += 1
                    continue

                digest = hashlib.sha256(raw_bytes).hexdigest()
                if (
                    isinstance(cached, dict)
                    and cached.get("secret_clean") is True
                    and cached.get("sha256") == digest
                ):
                    cached_cnt += 1
                    file_cache[rel] = {
                        "mtime_ns": st.st_mtime_ns,
                        "size": st.st_size,
                        "sha256": digest,
                        "secret_clean": True,
                        "nodes": cached.get("nodes") or [],
                        "edges": cached.get("edges") or [],
                    }
                    continue

                text = raw_bytes.decode("utf-8", errors="replace")
                pending_py_tasks.append(
                    (rel, text, st.st_mtime_ns, st.st_size, digest, suffix)
                )

            if pending_py_tasks:
                py_results = self._parse_python_tasks(pending_py_tasks)
                for (rel, _text, mtime_ns, size, digest, _suffix), (
                    is_clean,
                    f_nodes,
                    f_edges,
                ) in zip(pending_py_tasks, py_results, strict=True):
                    if not is_clean:
                        if rel in file_cache:
                            deletes.add(rel)
                        skipped_cnt += 1
                        continue
                    parsed_cnt += 1
                    upserts[rel] = {
                        "mtime_ns": mtime_ns,
                        "size": size,
                        "sha256": digest,
                        "secret_clean": True,
                        "nodes": f_nodes,
                        "edges": f_edges,
                    }
            cached_cnt += max(
                0, len(file_cache) - len(upserts) - len(deletes) - cached_cnt
            )

            if not upserts and not deletes:
                with self._lock:
                    self._file_cache.update(
                        {
                            k: file_cache[k]
                            for k in norm_changed
                            if k in file_cache and k in self._file_cache
                        }
                    )
                    dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    return GraphBuildReport(
                        workspace=str(self.root),
                        total_nodes=len(self.nodes),
                        total_edges=len(self.edges),
                        total_communities=len(set(self.communities.values())),
                        parsed_files=0,
                        cached_files=cached_cnt,
                        skipped_files=skipped_cnt,
                        build_ms=dt_ms,
                        graph_path=str(self.graph_path),
                    )
        else:
            # Full os.scandir workspace traversal
            entries, skipped_cnt = self._scandir_workspace(max_files)
            new_cache: dict[str, Any] = {}
            seen_rels: set[str] = set()

            for abs_path, rel_fast, suffix, st in entries:
                cached = file_cache.get(rel_fast) if incremental else None
                if (
                    incremental
                    and isinstance(cached, dict)
                    and cached.get("secret_clean") is True
                    and cached.get("mtime_ns") == st.st_mtime_ns
                    and cached.get("size") == st.st_size
                    and (now_ns - st.st_mtime_ns) >= _STAT_CACHE_SAFETY_WINDOW_NS
                    and isinstance(cached.get("sha256"), str)
                    and not self._is_secret_rel_cached(
                        rel_fast, os.path.basename(rel_fast)
                    )
                ):
                    cached_cnt += 1
                    seen_rels.add(rel_fast)
                    new_cache[rel_fast] = cached
                    continue

                p = Path(abs_path)
                rel = self._safe_rel_path(p)
                if not rel:
                    skipped_cnt += 1
                    continue

                cached = file_cache.get(rel) if incremental else None
                try:
                    raw_bytes = p.read_bytes()
                except OSError:
                    skipped_cnt += 1
                    continue
                if b"\x00" in raw_bytes or len(raw_bytes) > 512_000:
                    skipped_cnt += 1
                    continue

                digest = hashlib.sha256(raw_bytes).hexdigest()
                if (
                    incremental
                    and isinstance(cached, dict)
                    and cached.get("secret_clean") is True
                    and cached.get("sha256") == digest
                ):
                    cached_cnt += 1
                    seen_rels.add(rel)
                    new_cache[rel] = {
                        "mtime_ns": st.st_mtime_ns,
                        "size": st.st_size,
                        "sha256": digest,
                        "secret_clean": True,
                        "nodes": cached.get("nodes") or [],
                        "edges": cached.get("edges") or [],
                    }
                    continue

                text = raw_bytes.decode("utf-8", errors="replace")
                new_cache[rel] = None
                pending_py_tasks.append(
                    (rel, text, st.st_mtime_ns, st.st_size, digest, suffix)
                )

            if pending_py_tasks:
                py_results = self._parse_python_tasks(pending_py_tasks)
                for (rel, _text, mtime_ns, size, digest, _suffix), (
                    is_clean,
                    f_nodes,
                    f_edges,
                ) in zip(pending_py_tasks, py_results, strict=True):
                    if not is_clean:
                        new_cache.pop(rel, None)
                        skipped_cnt += 1
                        continue
                    seen_rels.add(rel)
                    parsed_cnt += 1
                    entry_dict = {
                        "mtime_ns": mtime_ns,
                        "size": size,
                        "sha256": digest,
                        "secret_clean": True,
                        "nodes": f_nodes,
                        "edges": f_edges,
                    }
                    new_cache[rel] = entry_dict
                    upserts[rel] = entry_dict

            if (
                incremental
                and parsed_cnt == 0
                and new_cache.keys() == file_cache.keys()
            ):
                with self._lock:
                    if self.nodes:
                        self._file_cache = new_cache
                        self._file_cache_loaded = True
                        total_nodes = len(self.nodes)
                        total_edges = len(self.edges)
                        total_communities = len(set(self.communities.values()))
                        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                        return GraphBuildReport(
                            workspace=str(self.root),
                            total_nodes=total_nodes,
                            total_edges=total_edges,
                            total_communities=total_communities,
                            parsed_files=0,
                            cached_files=cached_cnt,
                            skipped_files=skipped_cnt,
                            build_ms=dt_ms,
                            graph_path=str(self.graph_path),
                        )

            stat_refreshed = {}
            if incremental and use_delta_path:
                deletes = set(file_cache.keys()) - seen_rels
                for rel, entry in new_cache.items():
                    if (
                        rel not in upserts
                        and rel in file_cache
                        and entry is not file_cache[rel]
                    ):
                        stat_refreshed[rel] = entry
            else:
                # Full rebuild path
                partition_to_write: tuple[str, dict[str, int]] | None = None
                with self._lock:
                    self._build_full_from_cache(new_cache)
                    if _nx is not None:
                        topo = f"{self._topo_acc:032x}"
                        self.communities, partition_to_write = (
                            self._compute_or_load_communities(
                                topo=topo, write_disk=False
                            )
                        )
                        self._last_topo_hash = topo
                    else:
                        self.communities, partition_to_write = (
                            self._compute_or_load_communities(write_disk=False)
                        )
                        self._last_topo_hash = ""
                    self.reflector.prune_stale_nodes(self.nodes.keys())
                    self._persist_gen += 1
                    gen = self._persist_gen
                    total_nodes = len(self.nodes)
                    total_edges = len(self.edges)
                    total_communities = len(set(self.communities.values()))
                    self._schedule_background_compaction(
                        target_gen=gen,
                        partition_to_write=partition_to_write,
                    )

                dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                return GraphBuildReport(
                    workspace=str(self.root),
                    total_nodes=total_nodes,
                    total_edges=total_edges,
                    total_communities=total_communities,
                    parsed_files=parsed_cnt,
                    cached_files=cached_cnt,
                    skipped_files=skipped_cnt,
                    build_ms=dt_ms,
                    graph_path=str(self.graph_path),
                )

        # Incremental delta patch path
        partition_to_write = None
        need_full_snapshot = False
        with self._lock:
            if stat_refreshed:
                self._file_cache.update(stat_refreshed)
            self._apply_delta_updates(upserts, deletes)
            if _nx is not None:
                topo = f"{self._topo_acc:032x}"
                if topo != self._last_topo_hash or not self.communities:
                    self.communities, partition_to_write = (
                        self._compute_or_load_communities(topo=topo, write_disk=False)
                    )
                    self._last_topo_hash = topo
            else:
                self.communities, partition_to_write = (
                    self._compute_or_load_communities(write_disk=False)
                )
                self._last_topo_hash = ""
            self.reflector.prune_stale_nodes(self.nodes.keys())
            self._persist_gen += 1
            gen = self._persist_gen
            total_nodes = len(self.nodes)
            total_edges = len(self.edges)
            total_communities = len(set(self.communities.values()))
            snapshot_pending = self._persist_target_gen > 0 or (
                self._compact_thread is not None and self._compact_thread.is_alive()
            )
            if (
                snapshot_pending
                or not self.graph_path.is_file()
                or not self.cache_path.is_file()
            ):
                need_full_snapshot = True
                self._schedule_background_compaction(
                    target_gen=gen,
                    partition_to_write=partition_to_write,
                )

        if not need_full_snapshot:
            self._append_delta_journal(upserts, deletes, partition_to_write)

        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return GraphBuildReport(
            workspace=str(self.root),
            total_nodes=total_nodes,
            total_edges=total_edges,
            total_communities=total_communities,
            parsed_files=parsed_cnt,
            cached_files=cached_cnt,
            skipped_files=skipped_cnt,
            build_ms=dt_ms,
            graph_path=str(self.graph_path),
        )

    def _rebuild_adjacency(self) -> None:
        self.adj_out = defaultdict(list)
        self.adj_in = defaultdict(list)
        for ed in self.edges:
            u, v, r = ed["source"], ed["target"], ed["relation"]
            self.adj_out[u].append((v, r))
            self.adj_in[v].append((u, r))

    def _compute_directory_communities(self) -> dict[str, int]:
        partition: dict[str, int] = {}
        dir_groups: dict[str, list[str]] = defaultdict(list)
        parent_cache: dict[str, str] = {}
        for nid, nd in sorted(self.nodes.items()):
            sf = nd.get("source_file") or ""
            parent = parent_cache.get(sf)
            if parent is None:
                parent = str(Path(sf).parent)
                parent_cache[sf] = parent
            dir_groups[parent].append(nid)
        for cid, (_dir, members) in enumerate(sorted(dir_groups.items())):
            for m in members:
                partition[m] = cid
        return partition

    def _compute_or_load_communities(
        self,
        *,
        topo: str | None = None,
        write_disk: bool = True,
    ) -> tuple[dict[str, int], tuple[str, dict[str, int]] | None]:
        if _nx is None:
            return self._compute_directory_communities(), None

        if topo is None:
            topo = (
                f"{self._topo_acc:032x}"
                if self._incremental_ready
                else _topology_hash(
                    self.nodes.keys(),
                    ((e["source"], e["target"], e["relation"]) for e in self.edges),
                )
            )
        if self.partition_cache_path.is_file() and not ingest._is_symlink_or_reparse(
            str(self.partition_cache_path)
        ):
            try:
                pc = json.loads(self.partition_cache_path.read_text(encoding="utf-8"))
                if pc.get("topology_hash") == topo and isinstance(
                    pc.get("partition"), dict
                ):
                    return (
                        {
                            str(k): int(v)
                            for k, v in pc["partition"].items()
                            if k in self.nodes
                        },
                        None,
                    )
            except Exception as exc:
                _log.debug("Community cache read skipped: %s", exc)

        # Group deterministically via networkx louvain when available, else directory/component propagation
        partition: dict[str, int] = {}
        try:
            G = _nx.Graph()
            G.add_nodes_from(self.nodes.keys())
            for ed in self.edges:
                G.add_edge(ed["source"], ed["target"])
            comms = _nx.community.louvain_communities(G, seed=42)
            for cid, members in enumerate(
                sorted(comms, key=lambda c: (-len(c), min(c)))
            ):
                for m in members:
                    partition[m] = cid
        except Exception:
            # Pure-Python connected-component / directory grouping fallback
            partition = self._compute_directory_communities()

        if write_disk:
            try:
                _atomic_write_json(
                    self.partition_cache_path,
                    {"topology_hash": topo, "partition": partition},
                )
            except Exception as exc:
                _log.debug("Community cache write skipped: %s", exc)
            return partition, None
        return partition, (topo, partition)

    def _write_full_snapshots(
        self,
        gen: int,
        file_cache: dict[str, Any],
        nodes: dict[str, dict[str, Any]],
        edges: list[dict[str, Any]],
        communities: dict[str, int],
        partition_to_write: tuple[str, dict[str, int]] | None = None,
    ) -> None:
        with self._io_lock:
            if not self.root.is_dir():
                return
            if partition_to_write is not None:
                try:
                    _atomic_write_json(
                        self.partition_cache_path,
                        {
                            "topology_hash": partition_to_write[0],
                            "partition": partition_to_write[1],
                        },
                    )
                except Exception as exc:
                    _log.debug("Deferred community write skipped: %s", exc)
            _atomic_write_json(self.cache_path, file_cache)
            _atomic_write_json(
                self.graph_path,
                {
                    "version": 1,
                    "workspace": str(self.root),
                    "nodes": [
                        {"id": nid, **nd, "community": communities.get(nid, 0)}
                        for nid, nd in nodes.items()
                    ],
                    "links": edges,
                },
            )
            with self._lock:
                if self._persist_gen == gen:
                    try:
                        if (
                            self.delta_path.is_file()
                            and not ingest._is_symlink_or_reparse(str(self.delta_path))
                        ):
                            self.delta_path.unlink()
                    except OSError:
                        pass
                    self._delta_entries = 0
                    self._delta_bytes = 0

    def _append_delta_journal(
        self,
        upserts: dict[str, dict[str, Any]],
        deletes: set[str],
        partition_to_write: tuple[str, dict[str, int]] | None = None,
    ) -> None:
        record = {
            "v": 1,
            "upserts": upserts,
            "deletes": sorted(deletes),
        }
        line_bytes = (
            json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n"
        ).encode("utf-8")
        limit = _max_graph_bytes_limit()
        if len(line_bytes) > limit:
            raise ValueError(
                "Graph delta payload exceeds configured max graph byte limit."
            )

        should_compact = False
        with self._io_lock:
            if partition_to_write is not None:
                try:
                    _atomic_write_json(
                        self.partition_cache_path,
                        {
                            "topology_hash": partition_to_write[0],
                            "partition": partition_to_write[1],
                        },
                    )
                except Exception as exc:
                    _log.debug("Deferred community delta write skipped: %s", exc)
            self.storage_dir.mkdir(parents=True, exist_ok=True)
            if ingest._is_symlink_or_reparse(str(self.storage_dir)):
                raise ValueError(
                    "Refusing symlink/reparse graph storage directory (T49)."
                )
            if self.delta_path.exists() and ingest._is_symlink_or_reparse(
                str(self.delta_path)
            ):
                raise ValueError("Refusing symlink/reparse graph delta journal (T49).")
            existing_size = (
                self.delta_path.stat().st_size if self.delta_path.is_file() else 0
            )
            if existing_size + len(line_bytes) > limit:
                should_compact = True
            else:
                with open(self.delta_path, "ab") as fh:
                    fh.write(line_bytes)
                self._delta_entries += 1
                self._delta_bytes = existing_size + len(line_bytes)
                if (
                    self._delta_entries >= _DELTA_COMPACT_MAX_ENTRIES
                    or self._delta_bytes >= _DELTA_COMPACT_MAX_BYTES
                ):
                    should_compact = True

        if should_compact:
            self._schedule_background_compaction()

    def _schedule_background_compaction(
        self,
        *,
        target_gen: int | None = None,
        partition_to_write: tuple[str, dict[str, int]] | None = None,
    ) -> None:
        with self._lock:
            req_gen = self._persist_gen if target_gen is None else target_gen
            if req_gen > self._persist_target_gen:
                self._persist_target_gen = req_gen
            if partition_to_write is not None:
                self._pending_partition_to_write = partition_to_write
            if self._compact_thread is not None and self._compact_thread.is_alive():
                return
            t = threading.Thread(
                target=self._compact_snapshots_safe,
                daemon=True,
                name="hugur_graph_compact",
            )
            self._compact_thread = t
            t.start()

    def _compact_snapshots_safe(self) -> None:
        current = threading.current_thread()
        while True:
            with self._lock:
                if self._persist_target_gen <= 0:
                    if self._compact_thread is current:
                        self._compact_thread = None
                    return
                gen = self._persist_gen
                target_gen = self._persist_target_gen
                cache_snap = dict(self._file_cache)
                nodes_snap = dict(self.nodes)
                edges_snap = list(self.edges)
                comms_snap = dict(self.communities)
                part_snap = self._pending_partition_to_write
                self._pending_partition_to_write = None
            try:
                self._write_full_snapshots(
                    gen,
                    cache_snap,
                    nodes_snap,
                    edges_snap,
                    comms_snap,
                    part_snap,
                )
            except Exception:
                with self._lock:
                    if self._persist_target_gen <= target_gen:
                        self._persist_target_gen = 0
                        if self._compact_thread is current:
                            self._compact_thread = None
                        return
                continue
            with self._lock:
                if self._persist_target_gen <= gen:
                    self._persist_target_gen = 0
                    if self._compact_thread is current:
                        self._compact_thread = None
                    return

    def flush_compaction(self, timeout: float = 5.0) -> None:
        """Waits for any in-flight background snapshot persistence or compaction to finish."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        cur_thread = threading.current_thread()
        while True:
            with self._lock:
                t = self._compact_thread
            if t is None or t is cur_thread or not t.is_alive():
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                return
            t.join(timeout=remaining)

    def _replay_delta_journal(self) -> bool:
        """Replays any uncompacted delta.jsonl entries on top of file_cache.json."""
        if not self.delta_path.is_file() or ingest._is_symlink_or_reparse(
            str(self.delta_path)
        ):
            return False
        try:
            size = self.delta_path.stat().st_size
            if size <= 0 or size > _max_graph_bytes_limit():
                return False
            raw_text = self.delta_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False

        cache = self._load_file_cache_from_disk()
        applied = 0
        for raw_line in raw_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception as exc:
                # Tolerate a partial trailing line from an interrupted write
                _log.debug("Skipping partial delta journal line: %s", exc)
                continue
            if not isinstance(rec, dict):
                continue
            for rel in rec.get("deletes") or ():
                if isinstance(rel, str):
                    cache.pop(rel, None)
            upserts = rec.get("upserts")
            if isinstance(upserts, dict):
                for rel, entry in upserts.items():
                    if isinstance(rel, str) and isinstance(entry, dict):
                        cache[rel] = entry
            applied += 1

        if applied == 0:
            return False

        self._delta_entries = applied
        self._delta_bytes = size
        self._build_full_from_cache(cache)
        if _nx is not None:
            topo = f"{self._topo_acc:032x}"
            self.communities, _ = self._compute_or_load_communities(
                topo=topo, write_disk=False
            )
            self._last_topo_hash = topo
        else:
            self.communities, _ = self._compute_or_load_communities(write_disk=False)
            self._last_topo_hash = ""
        return True

    def _load_existing(self) -> None:
        if self._replay_delta_journal():
            return
        if not self.graph_path.is_file() or ingest._is_symlink_or_reparse(
            str(self.graph_path)
        ):
            return
        try:
            if self.graph_path.stat().st_size > _max_graph_bytes_limit():
                return
            data = json.loads(self.graph_path.read_text(encoding="utf-8"))
            for raw in data.get("nodes") or []:
                nid = str(raw.get("id") or "")
                if nid:
                    nd = dict(raw)
                    self.nodes[nid] = nd
                    self.communities[nid] = int(raw.get("community") or 0)
                    self._index_node_search(nid, nd)
            self.edges = [
                dict(e) for e in (data.get("links") or []) if isinstance(e, dict)
            ]
            self._topo_acc_value = 0
            self._topo_acc_dirty = True
            self._last_topo_hash = ""
            self._rebuild_adjacency()
        except Exception:
            self.nodes = {}
            self.edges = []
            self._clear_search_indexes()
            self._topo_acc_value = 0
            self._topo_acc_dirty = False
            self._last_topo_hash = ""
