"""Graph queries, impact analysis, and background workspace watcher."""

from __future__ import annotations

import heapq
import logging
import os
import re
import threading
import time
from collections import Counter, deque
from collections.abc import Iterable, Sequence
from typing import Any

from research import ingest, path_security
from research._graph_bridge_pkg.builder import _GraphBridgeBuildBase
from research._graph_bridge_pkg.extractors import (
    _BUILTIN_NOISE_LABELS,
    _CODE_EXTS,
    _EXCLUDED_DIRS,
    _RELATIONAL_INTENT_VERBS,
    AffectedReport,
    GraphQueryPack,
)

_log = logging.getLogger("research.graph_bridge")


class WorkspaceGraphBridge(_GraphBridgeBuildBase):
    """Persistent structural workspace knowledge graph (Graphify-inspired) for HUGUR."""

    def all_symbol_names(self) -> list[str]:
        with self._lock:
            return [
                str(nd.get("label") or "")
                for nd in self.nodes.values()
                if nd.get("kind") != "doc_section" and nd.get("label")
            ]

    def has_any_symbol(self, tokens: Iterable[str]) -> bool:
        with self._lock:
            if len(self._node_search_meta) != len(self.nodes):
                self._rebuild_search_indexes()
            sym_idx = self._symbol_index
            if not sym_idx:
                return False
            for tok in tokens:
                if not tok:
                    continue
                if tok in sym_idx:
                    return True
                norm = str(tok).strip().lower()
                if norm != tok and norm in sym_idx:
                    return True
            return False

    def god_nodes(self, limit: int = 8) -> list[dict[str, Any]]:
        with self._lock:
            ranked: list[tuple[int, str, dict[str, Any]]] = []
            for nid, nd in self.nodes.items():
                lbl = str(nd.get("label") or "")
                if lbl.lower() in _BUILTIN_NOISE_LABELS or nd.get("kind") in (
                    "file",
                    "doc",
                ):
                    continue
                deg = len(self.adj_out.get(nid, ())) + len(self.adj_in.get(nid, ()))
                if deg > 0:
                    ranked.append((deg, nid, nd))
            ranked.sort(key=lambda x: (-x[0], x[1]))
            return [
                {
                    "id": nid,
                    "label": nd.get("label"),
                    "source_file": nd.get("source_file"),
                    "line": nd.get("line", 1),
                    "degree": deg,
                    "community": self.communities.get(nid, 0),
                }
                for deg, nid, nd in ranked[:limit]
            ]

    def surprising_connections(self, limit: int = 8) -> list[dict[str, Any]]:
        with self._lock:
            bridges: list[dict[str, Any]] = []
            for ed in self.edges:
                if ed["relation"] in ("defines", "contains_doc"):
                    continue
                u, v = ed["source"], ed["target"]
                cu = self.communities.get(u, -1)
                cv = self.communities.get(v, -1)
                if cu != cv and cu >= 0 and cv >= 0:
                    bridges.append(
                        {
                            "source": u,
                            "target": v,
                            "relation": ed["relation"],
                            "source_community": cu,
                            "target_community": cv,
                            "confidence": ed.get("confidence", "EXTRACTED"),
                        }
                    )
            return bridges[:limit]

    def find_import_cycles(self, limit: int = 6) -> list[list[str]]:
        with self._lock:
            cycles: list[list[str]] = []
            state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
            stack: list[str] = []

            def _dfs(u: str) -> None:
                if len(cycles) >= limit:
                    return
                state[u] = 1
                stack.append(u)
                for v, rel in self.adj_out.get(u, ()):
                    if rel != "imports":
                        continue
                    st = state.get(v, 0)
                    if st == 1:
                        idx = stack.index(v)
                        cycles.append(stack[idx:] + [v])
                    elif st == 0:
                        _dfs(v)
                stack.pop()
                state[u] = 2

            for nid in sorted(self.nodes.keys()):
                if state.get(nid, 0) == 0 and len(cycles) < limit:
                    _dfs(nid)
            return cycles

    def affected(self, changed_files: Sequence[str], hops: int = 2) -> AffectedReport:
        """Traces blast-radius impact across callers, importers, and test modules."""
        with self._lock:
            norm_targets = {
                str(f).replace("\\", "/").lstrip("./").lower()
                for f in changed_files
                if f
            }
            seeds: list[str] = []
            for nid, nd in self.nodes.items():
                sf = str(nd.get("source_file") or "").lower()
                if sf in norm_targets or any(
                    sf.endswith("/" + t) or sf == t for t in norm_targets
                ):
                    seeds.append(nid)

            visited: set[str] = set(seeds)
            q: deque[tuple[str, int]] = deque((s, 0) for s in seeds)
            while q:
                cur, dist = q.popleft()
                if dist >= hops:
                    continue
                for nxt, _rel in list(self.adj_in.get(cur) or ()) + list(
                    self.adj_out.get(cur) or ()
                ):
                    if nxt not in visited:
                        visited.add(nxt)
                        q.append((nxt, dist + 1))

            aff_files = sorted(
                {
                    str(self.nodes[n].get("source_file") or "")
                    for n in visited
                    if n in self.nodes
                }
            )
            aff_tests = [f for f in aff_files if "test" in f.lower()]
            return AffectedReport(
                seeds=seeds,
                affected_nodes=sorted(visited),
                affected_files=aff_files,
                affected_tests=aff_tests,
                cycles_detected=self.find_import_cycles(limit=4),
            )

    def query_context(
        self,
        question: str,
        *,
        mode: str = "bfs",
        depth: int = 2,
        token_budget: int = 1800,
        seeds: Sequence[str] | None = None,
    ) -> GraphQueryPack:
        """Token-budgeted, seed-first + file-first subgraph retrieval with Reflect overlay."""
        t0 = time.perf_counter()
        schedule_warmup = False
        try:
            with self._lock:
                if not self.nodes:
                    return GraphQueryPack(text="", query_ms=0.0)

                terms = [
                    t.lower()
                    for t in re.findall(r"[A-Za-z0-9_.\-]{2,}", question or "")
                    if t.lower() not in _RELATIONAL_INTENT_VERBS
                ]
                scores: dict[str, float] = {}
                if seeds:
                    seed_ids = [s for s in seeds if s in self.nodes]
                else:
                    if len(self._node_search_meta) != len(self.nodes):
                        self._rebuild_search_indexes()
                    term_counts = Counter(terms)
                    meta = self._node_search_meta
                    exact_idx = self._exact_label
                    nodes_by_sf = self._nodes_by_source_file

                    if self._ngram_indexes_built:
                        lbl_bi = self._label_bigrams
                        lbl_tri = self._label_trigrams
                        path_bi = self._path_bigrams
                        path_tri = self._path_trigrams

                        for term, cnt in term_counts.items():
                            tlen = len(term)
                            exact_hits = exact_idx.get(term)
                            if exact_hits:
                                add_exact = 5.0 * cnt
                                for nid in exact_hits:
                                    scores[nid] = scores.get(nid, 0.0) + add_exact

                            lbl_cands = self._ngram_candidates(lbl_bi, lbl_tri, term)
                            if lbl_cands:
                                add_lbl = 2.5 * cnt
                                if tlen <= 3:
                                    if exact_hits:
                                        for nid in lbl_cands:
                                            if nid not in exact_hits:
                                                scores[nid] = (
                                                    scores.get(nid, 0.0) + add_lbl
                                                )
                                    else:
                                        for nid in lbl_cands:
                                            scores[nid] = scores.get(nid, 0.0) + add_lbl
                                else:
                                    if exact_hits:
                                        for nid in lbl_cands:
                                            if (
                                                nid not in exact_hits
                                                and term in meta[nid][0]
                                            ):
                                                scores[nid] = (
                                                    scores.get(nid, 0.0) + add_lbl
                                                )
                                    else:
                                        for nid in lbl_cands:
                                            if term in meta[nid][0]:
                                                scores[nid] = (
                                                    scores.get(nid, 0.0) + add_lbl
                                                )

                            path_cands = self._ngram_candidates(path_bi, path_tri, term)
                            if path_cands:
                                add_path = 1.5 * cnt
                                if tlen <= 3:
                                    for sf_low in path_cands:
                                        for nid in nodes_by_sf.get(sf_low, ()):
                                            scores[nid] = (
                                                scores.get(nid, 0.0) + add_path
                                            )
                                else:
                                    for sf_low in path_cands:
                                        if term in sf_low:
                                            for nid in nodes_by_sf.get(sf_low, ()):
                                                scores[nid] = (
                                                    scores.get(nid, 0.0) + add_path
                                                )
                    else:
                        schedule_warmup = True
                        for term, cnt in term_counts.items():
                            add_exact = 5.0 * cnt
                            add_lbl = 2.5 * cnt
                            add_path = 1.5 * cnt
                            for lbl_low, nids in exact_idx.items():
                                if term in lbl_low:
                                    add = add_exact if lbl_low == term else add_lbl
                                    for nid in nids:
                                        scores[nid] = scores.get(nid, 0.0) + add
                            for sf_low, nids in nodes_by_sf.items():
                                if term in sf_low:
                                    for nid in nids:
                                        scores[nid] = scores.get(nid, 0.0) + add_path

                    for nid in scores:
                        if meta[nid][2]:
                            scores[nid] *= 0.8

                    top6 = heapq.nsmallest(
                        6, scores.items(), key=lambda kv: (-kv[1], kv[0])
                    )
                    seed_ids = [nid for nid, _ in top6]

                if not seed_ids:
                    return GraphQueryPack(
                        text="", query_ms=round((time.perf_counter() - t0) * 1000.0, 2)
                    )

                visited: dict[str, int] = {s: 0 for s in seed_ids}
                frontier: deque[str] = deque(seed_ids)
                while frontier:
                    cur = frontier.popleft() if mode == "bfs" else frontier.pop()
                    d = visited[cur]
                    if d >= depth:
                        continue
                    for nxt, _rel in list(self.adj_out.get(cur) or ()) + list(
                        self.adj_in.get(cur) or ()
                    ):
                        if nxt not in visited:
                            visited[nxt] = d + 1
                            frontier.append(nxt)
                        if len(visited) >= 80:
                            break

                overlay = self.reflector.build_node_overlay(
                    known_node_ids=set(visited.keys())
                )
                char_budget = max(450, int(token_budget) * 3)
                ordered = sorted(
                    visited.keys(),
                    key=lambda n: (
                        visited[n],
                        -scores.get(n, 0.0),
                        -(len(self.adj_in.get(n, ())) + len(self.adj_out.get(n, ()))),
                        n,
                    ),
                )

                lines: list[str] = ["[WORKSPACE STRUCTURAL GRAPH]"]
                used_chars = len(lines[0])
                files_touched: set[str] = set()
                cluster_ids: set[int] = set()
                warnings: list[str] = []

                for nid in ordered:
                    nd = self.nodes.get(nid)
                    if not nd:
                        continue
                    sf = str(nd.get("source_file") or "")
                    if sf:
                        files_touched.add(sf)
                    cid = self.communities.get(nid, 0)
                    cluster_ids.add(cid)
                    entry = f"- NODE `{nd.get('label')}` ({nd.get('kind')}, c={cid}) @ {sf}:{nd.get('line', 1)}"
                    out_rels = [
                        f"->{self.nodes[v].get('label')}({r})"
                        for v, r in self.adj_out.get(nid, ())[:3]
                        if v in self.nodes
                    ]
                    if out_rels:
                        entry += " | " + ", ".join(out_rels)
                    notes = overlay.get(nid)
                    if notes:
                        entry += " | NOTES: " + " ; ".join(notes)
                        warnings.extend(notes)

                    if used_chars + len(entry) + 1 > char_budget:
                        break
                    lines.append(entry)
                    used_chars += len(entry) + 1

                return GraphQueryPack(
                    text="\n".join(lines),
                    seed_node_ids=seed_ids,
                    cluster_ids=sorted(cluster_ids),
                    files_touched=sorted(files_touched),
                    overlay_warnings=list(dict.fromkeys(warnings))[:6],
                    query_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                )
        finally:
            if schedule_warmup:
                self._schedule_ngram_warmup()

    def architecture_overview(self, token_budget: int = 1200) -> str:
        """Compact workspace map (god nodes + bridges + cycles) for PM/Architect sprint start."""
        with self._lock:
            if not self.nodes:
                return ""
            gods = self.god_nodes(limit=6)
            bridges = self.surprising_connections(limit=5)
            cycles = self.find_import_cycles(limit=3)
            parts = [
                f"[GRAPHIFY ARCHITECTURE OVERVIEW: {len(self.nodes)} nodes, {len(self.edges)} edges, {len(set(self.communities.values()))} clusters]"
            ]
            if gods:
                parts.append(
                    "God Nodes: "
                    + ", ".join(
                        f"{g['label']} ({g['source_file']}:{g['line']}, deg={g['degree']})"
                        for g in gods
                    )
                )
            if bridges:
                parts.append(
                    "Cross-Module Bridges: "
                    + "; ".join(
                        f"{b['source']} -[{b['relation']}]-> {b['target']}"
                        for b in bridges
                    )
                )
            if cycles:
                parts.append(
                    "Import Cycles Warning: "
                    + "; ".join(" -> ".join(c) for c in cycles)
                )
            out = "\n".join(parts)
            return out[: token_budget * 3]


class WorkspaceGraphWatcher:
    """Debounced background watcher triggering incremental AST delta updates on save."""

    def __init__(self, bridge: WorkspaceGraphBridge, debounce_sec: float = 1.5) -> None:
        self.bridge = bridge
        self.debounce_sec = max(0.3, float(debounce_sec))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_sig: tuple[int, float] | None = None
        self._last_stats: dict[str, tuple[int, int]] = {}

    def _scan_workspace_stats(self) -> dict[str, tuple[int, int]]:
        stats_map: dict[str, tuple[int, int]] = {}
        stack: list[tuple[str, str]] = [(str(self.bridge.root), "")]

        while stack:
            cur_dir, rel_dir = stack.pop()
            try:
                with os.scandir(cur_dir) as it:
                    entries = list(it)
            except OSError:
                continue
            for entry in entries:
                name = entry.name
                try:
                    if entry.is_symlink():
                        continue
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    if (
                        name.lower() in _EXCLUDED_DIRS
                        or name.startswith(".")
                        or ingest._is_symlink_or_reparse(entry.path)
                    ):
                        continue
                    child_rel = f"{rel_dir}/{name}" if rel_dir else name
                    stack.append((entry.path, child_rel))
                    continue
                _, ext = os.path.splitext(name)
                if ext.lower() not in _CODE_EXTS:
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if path_security.stat_is_symlink_or_reparse(st):
                    continue
                rel = f"{rel_dir}/{name}" if rel_dir else name
                stats_map[rel] = (st.st_mtime_ns, st.st_size)
        return stats_map

    def _poll_changed_paths(self) -> list[str]:
        cur_stats = self._scan_workspace_stats()
        prev_stats = self._last_stats
        changed: list[str] = []
        for rel, sig in cur_stats.items():
            if prev_stats.get(rel) != sig:
                changed.append(rel)
        for rel in prev_stats:
            if rel not in cur_stats:
                changed.append(rel)
        self._last_stats = cur_stats
        if cur_stats:
            latest_ns = max(v[0] for v in cur_stats.values())
            self._last_sig = (len(cur_stats), latest_ns / 1e9)
        else:
            self._last_sig = (0, 0.0)
        return changed

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._last_stats = self._scan_workspace_stats()
        if self._last_stats:
            latest_ns = max(v[0] for v in self._last_stats.values())
            self._last_sig = (len(self._last_stats), latest_ns / 1e9)
        else:
            self._last_sig = (0, 0.0)
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="hugur_graph_watcher"
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        self.bridge.flush_compaction(timeout=2.0)

    def _loop(self) -> None:
        while not self._stop.wait(self.debounce_sec):
            try:
                changed = self._poll_changed_paths()
                if changed:
                    self.bridge.ensure_index(incremental=True, changed_paths=changed)
            except Exception as exc:
                _log.debug("WorkspaceGraphWatcher poll iteration failed: %s", exc)
