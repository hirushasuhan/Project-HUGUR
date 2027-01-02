"""Internal indexer submodule for research/model_hub.py."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from research import (
    gguf_utils,
    ingest,
    model_resource_manager,
)
from research._model_hub_pkg.catalog import (
    MAX_INDEX_FILES,
    MAX_SCAN_DEPTH,
    MAX_WATCH_FOLDERS,
    _atomic_write_json,
    _get_pai_home,
    get_gguf_index_path,
)
from research._model_hub_pkg.search import (
    _extract_quant_from_filename,
    _fit_badge_from_mode,
    _infer_capabilities,
)

# ---------------------------------------------------------------------------
# Persistent Local GGUF Indexer (~/.pai/gguf_index.json)
# ---------------------------------------------------------------------------


_log = logging.getLogger("research.model_hub")


def detect_known_external_folders() -> list[dict[str, Any]]:
    """Detects common external GGUF directories such as LM Studio (~/.lmstudio/models)."""
    home = Path.home()
    candidates = [
        ("LM Studio", home / ".lmstudio" / "models"),
        ("LM Studio Cache", home / ".cache" / "lm-studio" / "models"),
        ("HUGUR GGUF", _get_pai_home() / "models" / "gguf"),
    ]
    detected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for label, path in candidates:
        try:
            if not path.is_dir() or ingest._is_symlink_or_reparse(str(path)):
                continue
            norm = str(path.resolve())
            if norm.lower() in seen:
                continue
            seen.add(norm.lower())
            detected.append(
                {
                    "label": label,
                    "path": norm,
                    "exists": True,
                }
            )
        except OSError:
            continue
    return detected


def _validate_watch_folder_path(folder_path: str) -> tuple[bool, str, Path | None]:
    raw = (folder_path or "").strip()
    if not raw:
        return False, "Watch folder path cannot be empty.", None
    if any(ord(c) < 32 for c in raw):
        return False, "Control characters rejected in folder path.", None
    if ingest.has_ads_colon(raw) or ingest.is_reserved_device_name(Path(raw).name):
        return False, "Reserved device or alternate data stream path rejected.", None
    if ingest._is_symlink_or_reparse(raw):
        return False, "Symlink or reparse point watch folder rejected.", None
    p = Path(raw)
    if not p.exists() or not p.is_dir():
        return False, f"Directory does not exist: {raw}", None
    try:
        resolved = p.resolve()
    except OSError as exc:
        return False, f"Could not resolve directory: {exc}", None
    if ingest._is_symlink_or_reparse(str(resolved)):
        return False, "Symlink or reparse point watch folder rejected.", None
    return True, "", resolved


_INDEX_STATE_CACHE_MAX = 32

_INDEX_STATE_CACHE_LOCK = threading.Lock()

_INDEX_STATE_CACHE: OrderedDict[tuple[str, int, int], dict[str, Any]] = OrderedDict()


def _clone_index_state(state: dict[str, Any]) -> dict[str, Any]:
    out = dict(state)
    wfs = state.get("watch_folders")
    if isinstance(wfs, list):
        out["watch_folders"] = [dict(w) if isinstance(w, dict) else w for w in wfs]
    models = state.get("models")
    if isinstance(models, dict):
        cloned_models: dict[str, Any] = {}
        for k, m in models.items():
            if isinstance(m, dict):
                mc = dict(m)
                if isinstance(mc.get("shard_paths"), list):
                    mc["shard_paths"] = list(mc["shard_paths"])
                cloned_models[k] = mc
            else:
                cloned_models[k] = m
        out["models"] = cloned_models
    prefs = state.get("runtime_prefs")
    if isinstance(prefs, dict):
        out["runtime_prefs"] = dict(prefs)
    return out


class LocalGGUFIndexer:
    """Incremental, symlink-safe persistent GGUF indexer stored at ~/.pai/gguf_index.json."""

    def __init__(
        self,
        index_path: Path | None = None,
        *,
        max_depth: int = MAX_SCAN_DEPTH,
        max_files: int = MAX_INDEX_FILES,
    ) -> None:
        self.index_path = index_path
        self.max_depth = max(1, int(max_depth))
        self.max_files = max(1, int(max_files))
        self._lock = threading.RLock()
        self._reindex_lock = threading.Lock()

    def _get_index_path(self) -> Path:
        return self.index_path if self.index_path is not None else get_gguf_index_path()

    def _load_state(self) -> dict[str, Any]:
        with self._lock:
            p = self._get_index_path()
            if p.is_file():
                try:
                    st = p.stat()
                    try:
                        resolved_key = str(p.resolve())
                    except OSError:
                        resolved_key = str(p)
                    mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
                    cache_key = (resolved_key, mtime_ns, st.st_size)
                    with _INDEX_STATE_CACHE_LOCK:
                        cached = _INDEX_STATE_CACHE.get(cache_key)
                        if cached is not None:
                            _INDEX_STATE_CACHE.move_to_end(cache_key)
                            return _clone_index_state(cached)

                    data = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        data.setdefault("version", 1)
                        data.setdefault("watch_folders", [])
                        data.setdefault("models", {})
                        data.setdefault("runtime_prefs", {})
                        with _INDEX_STATE_CACHE_LOCK:
                            for old_key in [
                                k for k in _INDEX_STATE_CACHE if k[0] == resolved_key
                            ]:
                                _INDEX_STATE_CACHE.pop(old_key, None)
                            _INDEX_STATE_CACHE[cache_key] = _clone_index_state(data)
                            _INDEX_STATE_CACHE.move_to_end(cache_key)
                            while len(_INDEX_STATE_CACHE) > _INDEX_STATE_CACHE_MAX:
                                _INDEX_STATE_CACHE.popitem(last=False)
                        return data
                except Exception as exc:
                    _log.debug("Ignoring index read error: %s", exc)
            return {
                "version": 1,
                "watch_folders": [],
                "models": {},
                "runtime_prefs": {},
                "last_scan_ts": 0.0,
            }

    def _save_state(self, state: dict[str, Any]) -> None:
        with self._lock:
            p = self._get_index_path()
            _atomic_write_json(p, state)
            try:
                st = p.stat()
                try:
                    resolved_key = str(p.resolve())
                except OSError:
                    resolved_key = str(p)
                mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
                cache_key = (resolved_key, mtime_ns, st.st_size)
                cached_copy = _clone_index_state(state)
                cached_copy.setdefault("version", 1)
                cached_copy.setdefault("watch_folders", [])
                cached_copy.setdefault("models", {})
                cached_copy.setdefault("runtime_prefs", {})
                with _INDEX_STATE_CACHE_LOCK:
                    for old_key in [
                        k for k in _INDEX_STATE_CACHE if k[0] == resolved_key
                    ]:
                        _INDEX_STATE_CACHE.pop(old_key, None)
                    _INDEX_STATE_CACHE[cache_key] = cached_copy
                    _INDEX_STATE_CACHE.move_to_end(cache_key)
                    while len(_INDEX_STATE_CACHE) > _INDEX_STATE_CACHE_MAX:
                        _INDEX_STATE_CACHE.popitem(last=False)
            except OSError:
                pass

    def list_watch_folders(self) -> list[dict[str, Any]]:
        with self._lock:
            state = self._load_state()
            folders = []
            models = state.get("models", {})
            for wf in state.get("watch_folders", []):
                wf_path = str(wf.get("path") or "")
                count = sum(
                    1 for m in models.values() if m.get("watch_folder") == wf_path
                )
                folders.append(
                    {
                        "path": wf_path,
                        "label": wf.get("label") or Path(wf_path).name or wf_path,
                        "added_at": wf.get("added_at", 0.0),
                        "model_count": count,
                        "exists": Path(wf_path).is_dir(),
                    }
                )
            return folders

    def add_watch_folder(
        self,
        folder_path: str,
        *,
        label: str = "",
        scan_now: bool = True,
        hw_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ok, err, resolved = _validate_watch_folder_path(folder_path)
        if not ok or resolved is None:
            return {"success": False, "error": err}

        norm = str(resolved)
        with self._lock:
            state = self._load_state()
            existing = state.get("watch_folders", [])
            if len(existing) >= MAX_WATCH_FOLDERS and not any(
                w.get("path") == norm for w in existing
            ):
                return {
                    "success": False,
                    "error": f"Maximum watch folder limit ({MAX_WATCH_FOLDERS}) reached.",
                }
            if not any(w.get("path") == norm for w in existing):
                existing.append(
                    {
                        "path": norm,
                        "label": (label or resolved.name or norm).strip(),
                        "added_at": time.time(),
                    }
                )
                state["watch_folders"] = existing
                self._save_state(state)

        scan_stats = None
        if scan_now:
            scan_stats = self.reindex(folders=[norm], hw_snapshot=hw_snapshot)
        return {
            "success": True,
            "path": norm,
            "watch_folders": self.list_watch_folders(),
            "scan": scan_stats,
        }

    def remove_watch_folder(self, folder_path: str) -> dict[str, Any]:
        """Unlinks a watch folder and removes its index records ONLY — NEVER deletes files on disk."""
        raw = (folder_path or "").strip()
        if not raw:
            return {"success": False, "error": "Folder path is required."}
        try:
            norm = str(Path(raw).resolve())
        except OSError:
            norm = raw

        norm_targets = {os.path.normcase(raw), os.path.normcase(norm)}
        with self._lock:
            state = self._load_state()
            before_wf = len(state.get("watch_folders", []))
            state["watch_folders"] = [
                w
                for w in state.get("watch_folders", [])
                if os.path.normcase(str(w.get("path") or "")) not in norm_targets
            ]
            removed_models = 0
            new_models: dict[str, Any] = {}
            for k, m in state.get("models", {}).items():
                if os.path.normcase(str(m.get("watch_folder") or "")) in norm_targets:
                    removed_models += 1
                else:
                    new_models[k] = m
            state["models"] = new_models
            self._save_state(state)

        return {
            "success": True,
            "removed": len(state["watch_folders"]) < before_wf,
            "removed_index_records": removed_models,
            "watch_folders": self.list_watch_folders(),
        }

    def set_model_runtime(self, model_name: str, runtime: str) -> dict[str, Any]:
        rt = (runtime or "").strip().lower()
        if rt not in ("llama.cpp", "ollama"):
            return {
                "success": False,
                "error": "Runtime must be 'llama.cpp' or 'ollama'.",
            }
        key = (model_name or "").strip().lower()
        if not key:
            return {"success": False, "error": "Model name is required."}
        with self._lock:
            state = self._load_state()
            state.setdefault("runtime_prefs", {})[key] = rt
            for m in state.get("models", {}).values():
                if (
                    str(m.get("name", "")).lower() == key
                    or str(m.get("path", "")).lower() == key
                ):
                    m["preferred_runtime"] = rt
            self._save_state(state)
        return {"success": True, "model": model_name, "runtime": rt}

    def get_model_runtime(self, model_name: str, default: str = "llama.cpp") -> str:
        key = (model_name or "").strip().lower()
        with self._lock:
            state = self._load_state()
            pref = state.get("runtime_prefs", {}).get(key)
            if pref in ("llama.cpp", "ollama"):
                return pref
        return default

    def _safe_walk_gguf(self, root: Path) -> tuple[list[Path], int, bool]:
        """Bounded, symlink-safe recursive directory traversal returning (.gguf paths, skipped_symlinks, capped)."""
        return gguf_utils._walk_safe_gguf_files(
            root,
            max_depth=self.max_depth,
            max_files=self.max_files,
            is_symlink_fn=ingest._is_symlink_or_reparse,
        )

    def reindex(
        self,
        *,
        folders: Sequence[str] | None = None,
        force: bool = False,
        hw_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Incrementally scans watch folders by (mtime_ns, size), parses new/changed GGUF headers, and computes fit."""

        def _norm_folder_key(folder_str: str) -> str:
            try:
                return os.path.normcase(str(Path(folder_str).resolve()))
            except OSError:
                return os.path.normcase(folder_str)

        t0 = time.time()
        with self._reindex_lock:
            # Phase 1: Brief locked snapshot of current watch folders and indexed models.
            with self._lock:
                state = self._load_state()
                watch_list = [
                    str(w.get("path") or "")
                    for w in state.get("watch_folders", [])
                    if w.get("path")
                ]
                pre_scan_watch_norm = {_norm_folder_key(wf) for wf in watch_list}
                target_folders = list(folders) if folders is not None else watch_list
                snapshot_models: dict[str, dict[str, Any]] = {
                    k: dict(v)
                    for k, v in state.get("models", {}).items()
                    if isinstance(v, dict)
                }

            # Phase 2: Unlocked disk traversal, stat calls, and GGUF header parsing.
            parsed_count = 0
            skipped_unchanged = 0
            skipped_symlinks = 0
            invalid_count = 0
            capped_any = False

            seen_paths_in_targets: set[str] = set()
            updated_models: dict[str, dict[str, Any]] = {}

            for wf_str in target_folders:
                ok, _err, wf_res = _validate_watch_folder_path(wf_str)
                if not ok or wf_res is None:
                    continue
                wf_norm = str(wf_res)
                gguf_files, sk_sym, was_capped = self._safe_walk_gguf(wf_res)
                skipped_symlinks += sk_sym
                capped_any = capped_any or was_capped

                # Group by parent directory to associate mmproj files & split shards cleanly
                for bundle in gguf_utils.group_gguf_bundles(gguf_files):
                    gf = bundle.primary_path
                    shard_count = bundle.shard_count
                    shard_paths = [str(sp) for sp in bundle.shard_paths]
                    total_bytes = bundle.total_bytes
                    mmproj_path = bundle.mmproj_path
                    norm_p = str(gf)
                    seen_paths_in_targets.add(norm_p)
                    try:
                        st = gf.stat()
                    except OSError:
                        continue
                    mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
                    prev = snapshot_models.get(norm_p)

                    if (
                        not force
                        and isinstance(prev, dict)
                        and prev.get("mtime_ns") == mtime_ns
                        and prev.get("size_bytes") == total_bytes
                        and prev.get("shard_count", 1) == shard_count
                        and prev.get("mmproj_path", "") == mmproj_path
                    ):
                        skipped_unchanged += 1
                        continue

                    meta = model_resource_manager.inspect_gguf_metadata(gf)
                    if not meta.get("valid"):
                        invalid_count += 1
                        continue

                    parsed_count += 1
                    display_name = bundle.base_name
                    quant = _extract_quant_from_filename(gf.name)
                    size_gb = round(total_bytes / (1024**3), 3)

                    updated_models[norm_p] = {
                        "id": display_name.lower(),
                        "name": display_name,
                        "gguf_name": str(meta.get("name") or display_name),
                        "path": norm_p,
                        "watch_folder": wf_norm,
                        "mtime_ns": mtime_ns,
                        "size_bytes": total_bytes,
                        "size_gb": size_gb,
                        "quantization": quant,
                        "arch": str(meta.get("arch") or "llama"),
                        "num_layers": int(meta.get("num_layers") or 32),
                        "native_ctx": int(meta.get("native_ctx") or 8192),
                        "num_heads": int(meta.get("num_heads") or 32),
                        "num_kv_heads": int(meta.get("num_kv_heads") or 8),
                        "shard_count": shard_count,
                        "shard_paths": shard_paths,
                        "mmproj_path": mmproj_path,
                        "has_vision": bool(mmproj_path)
                        or ("vision" in _infer_capabilities(display_name)),
                        "preferred_runtime": "llama.cpp",
                        "indexed_at": time.time(),
                    }

            # Phase 3: Re-acquire self._lock to merge scan results onto the latest state.
            target_set = {_norm_folder_key(wf_str) for wf_str in target_folders}
            with self._lock:
                latest_state = self._load_state()
                latest_watch_norm = {
                    _norm_folder_key(str(w.get("path") or ""))
                    for w in latest_state.get("watch_folders", [])
                    if w.get("path")
                }
                removed_during_scan = pre_scan_watch_norm - latest_watch_norm
                latest_models: dict[str, dict[str, Any]] = latest_state.get(
                    "models", {}
                )
                latest_runtime_prefs: dict[str, str] = latest_state.get(
                    "runtime_prefs", {}
                )

                for norm_p, rec in updated_models.items():
                    wf_key = _norm_folder_key(str(rec.get("watch_folder") or ""))
                    if wf_key in removed_during_scan:
                        continue
                    name_key = str(rec.get("name") or "").lower()
                    path_key = str(rec.get("path") or norm_p).lower()
                    rec["preferred_runtime"] = (
                        latest_runtime_prefs.get(name_key)
                        or latest_runtime_prefs.get(path_key)
                        or "llama.cpp"
                    )
                    latest_models[norm_p] = rec

                # Prune deleted files belonging to scanned target folders
                pruned = 0
                for k in list(latest_models.keys()):
                    wf_key = _norm_folder_key(
                        str(latest_models[k].get("watch_folder") or "")
                    )
                    if wf_key in target_set and k not in seen_paths_in_targets:
                        latest_models.pop(k, None)
                        pruned += 1

                latest_state["models"] = latest_models
                latest_state["last_scan_ts"] = time.time()
                self._save_state(latest_state)

        models_with_fit = self.list_indexed_models(hw_snapshot=hw_snapshot)
        return {
            "success": True,
            "parsed": parsed_count,
            "skipped_unchanged": skipped_unchanged,
            "skipped_symlinks": skipped_symlinks,
            "invalid": invalid_count,
            "pruned": pruned,
            "capped": capped_any,
            "duration_ms": round((time.time() - t0) * 1000.0, 1),
            "total_models": len(models_with_fit),
            "models": models_with_fit,
        }

    def list_indexed_models(
        self,
        *,
        hw_snapshot: dict[str, Any] | None = None,
        include_fit: bool = True,
    ) -> list[dict[str, Any]]:
        """Returns all indexed GGUF models, optionally enriched with live hardware fit matrix."""
        with self._lock:
            state = self._load_state()
            raw_models = [
                dict(m) for m in state.get("models", {}).values() if isinstance(m, dict)
            ]

        if not raw_models:
            return []

        if not include_fit:
            out: list[dict[str, Any]] = []
            for m in raw_models:
                m["runtime"] = m.get("preferred_runtime") or "llama.cpp"
                m["external"] = True
                out.append(m)
            out.sort(key=lambda x: str(x.get("name", "")).lower())
            return out

        fit_rows = model_resource_manager.build_model_fit_matrix(
            raw_models, hw_snapshot=hw_snapshot
        )
        out = []
        for idx, m in enumerate(raw_models):
            fit_raw = fit_rows[idx] if idx < len(fit_rows) else {}
            badge_info = _fit_badge_from_mode(
                str(fit_raw.get("fit_mode") or "CPU_RAM_ONLY")
            )
            num_layers = int(m.get("num_layers") or fit_raw.get("num_layers") or 32)
            ngl = min(num_layers, int(fit_raw.get("recommended_gpu_layers") or 0))
            m["fit"] = {
                "fit_mode": str(fit_raw.get("fit_mode") or "CPU_RAM_ONLY"),
                "fit_badge": badge_info["fit_badge"],
                "fit_level": badge_info["fit_level"],
                "fits": bool(badge_info["fits"] and fit_raw.get("allowed", True)),
                "allowed": bool(fit_raw.get("allowed", True)),
                "gpu_layers": ngl,
                "total_layers": num_layers,
                "recommended_ctx_size": int(
                    fit_raw.get("recommended_ctx_size") or m.get("native_ctx") or 4096
                ),
                "kv_cache_mb": round(float(fit_raw.get("kv_cache_mb") or 0.0), 1),
                "advisory": str(fit_raw.get("advisory") or ""),
            }
            m["runtime"] = m.get("preferred_runtime") or "llama.cpp"
            m["external"] = True
            out.append(m)

        out.sort(key=lambda x: str(x.get("name", "")).lower())
        return out

    def find_model_by_name(self, model_name: str) -> dict[str, Any] | None:
        target = (model_name or "").strip().lower()
        if not target:
            return None
        with self._lock:
            state = self._load_state()
            for m in state.get("models", {}).values():
                if not isinstance(m, dict):
                    continue
                if target in (
                    str(m.get("name", "")).lower(),
                    str(m.get("id", "")).lower(),
                    str(m.get("gguf_name", "")).lower(),
                    Path(str(m.get("path", ""))).stem.lower(),
                ):
                    return dict(m)
        return None
