"""Internal lifecycle submodule for research.local_sidecars."""

from __future__ import annotations

import concurrent.futures
import contextlib
import http.client
import json
import logging
import os
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from research import (
    ingest,
    model_resource_manager,
    net_guard,  # noqa: F401
)
from research._local_sidecars_pkg.catalog import (
    BONSAI_MODEL_CATALOG,
    LLAMA_SIDECAR_ENDPOINT,
    LOCAL_IMAGE_MODEL_CATALOG,
    _get_pai_home,
    _validate_loopback_url,
    find_llama_server_binary,
    get_gguf_models_dir,
    get_image_models_dir,
)
from research._local_sidecars_pkg.hardware import (
    check_runtime_admission,
    resolve_gguf_bundle_for_load,
)
from research.gguf_utils import (
    _GGUF_QUANT_RE as _GGUF_QUANT_RE,
)
from research.gguf_utils import (
    _GGUF_SHARD_STEM_RE as _GGUF_SHARD_STEM_RE,
)
from research.gguf_utils import (
    GGUF_SHARD_RE as GGUF_SHARD_RE,
)
from research.gguf_utils import (
    GGUFBundle as GGUFBundle,
)
from research.gguf_utils import (
    _iter_safe_gguf_files as _iter_safe_gguf_files,
)
from research.gguf_utils import (
    _normalize_gguf_base_name as _normalize_gguf_base_name,
)
from research.gguf_utils import (
    _select_companion_mmproj as _select_companion_mmproj,
)
from research.gguf_utils import (
    _walk_safe_gguf_files as _walk_safe_gguf_files,
)
from research.gguf_utils import (
    group_gguf_bundles as group_gguf_bundles,
)
from research.gguf_utils import (
    parse_gguf_quantization as parse_gguf_quantization,
)
from research.subprocess_win32 import no_window_kwargs

_log = logging.getLogger("research.local_sidecars")


class _SidecarLifecycleMixin:
    """Lifecycle, health, telemetry, and model discovery mixin for SidecarRuntimeManager."""

    def __init__(
        self,
        llama_endpoint: str = LLAMA_SIDECAR_ENDPOINT,
        storage_root: str | Path | None = None,
        extra_roots: list[str | Path] | None = None,
        external_gguf_roots: list[str | Path] | None = None,
    ) -> None:
        self.llama_endpoint = _validate_loopback_url(llama_endpoint)
        self.storage_root = Path(str(storage_root)) if storage_root else None
        self.extra_roots: list[Path] = [
            Path(str(r)) for r in (extra_roots or []) if str(r or "").strip()
        ]
        self.external_gguf_roots: list[Path] = [
            Path(str(r)) for r in (external_gguf_roots or []) if str(r or "").strip()
        ]
        self._llama_lock = threading.RLock()
        self._llama_startup_lock = threading.Lock()
        self._stop_generation: int = 0
        self._llama_proc: subprocess.Popen | None = None
        self._loaded_model_path: Path | None = None
        self._loaded_mmproj_path: Path | None = None
        self._loaded_draft_model_path: Path | None = None
        self._loaded_draft_params: tuple[int | None, float | None] = (None, None)
        self._active_requests: int = 0
        self._starting_count: int = 0
        self._last_llama_used_ts: float = 0.0
        self._idle_reaper_started: bool = False
        self._loaded_model_name: str | None = None

    @staticmethod
    def _canonical_model_path(path: Path | str) -> Path:
        p = Path(str(path))
        try:
            return p.resolve(strict=False)
        except Exception:
            return Path(os.path.abspath(str(p)))

    @contextlib.contextmanager
    def _active_llama_request(self):
        with self._llama_lock:
            self._active_requests += 1
            self._last_llama_used_ts = time.time()
        try:
            yield
        finally:
            with self._llama_lock:
                self._active_requests = max(0, self._active_requests - 1)
                self._last_llama_used_ts = time.time()

    def _resolve_idle_timeout_sec(self, idle_timeout_sec: float | None = None) -> float:
        if idle_timeout_sec is not None:
            return float(idle_timeout_sec)
        model_name = self._loaded_model_name
        if not model_name and self._loaded_model_path is not None:
            model_name = self._loaded_model_path.name
        try:
            from research import config as _cfg_mod

            return float(_cfg_mod.get_effective_idle_ttl_seconds(model_name))
        except Exception:
            return 300.0

    def _reap_idle_llama_once(self, idle_timeout_sec: float | None = None) -> bool:
        proc_to_stop: subprocess.Popen | None = None
        with self._llama_lock:
            effective_timeout = self._resolve_idle_timeout_sec(idle_timeout_sec)
            if effective_timeout <= 0.0:
                return False
            proc = self._llama_proc
            if (
                proc is not None
                and proc.poll() is None
                and self._active_requests == 0
                and self._starting_count == 0
                and self._last_llama_used_ts > 0.0
                and (time.time() - self._last_llama_used_ts) > effective_timeout
            ):
                self._stop_generation += 1
                proc_to_stop = proc
                self._llama_proc = None
                self._loaded_model_path = None
                self._loaded_model_name = None
                self._loaded_mmproj_path = None
                self._loaded_draft_model_path = None
                self._loaded_draft_params = (None, None)
            else:
                return False
        self._terminate_llama_proc(proc_to_stop)
        return True

    def _start_idle_reaper(self, idle_timeout_sec: float | None = None) -> None:
        with self._llama_lock:
            if self._idle_reaper_started:
                return
            self._idle_reaper_started = True

        def _reap_loop() -> None:
            while True:
                time.sleep(30.0)
                try:
                    self._reap_idle_llama_once(idle_timeout_sec)
                except Exception as exc:
                    _log.debug("Ignoring lifecycle cleanup error: %s", exc)

        threading.Thread(
            target=_reap_loop, name="pai_llama_idle_reaper", daemon=True
        ).start()

    @staticmethod
    def _loopback_http_get(
        base: str, path: str, timeout: float, max_bytes: int = 512 * 1024
    ) -> tuple[int, bytes]:
        parsed = urllib.parse.urlparse(base)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        prefix = parsed.path.rstrip("/")
        req_path = f"{prefix}{path}"
        conn_cls = (
            http.client.HTTPSConnection
            if parsed.scheme == "https"
            else http.client.HTTPConnection
        )
        conn = conn_cls(host, port, timeout=max(0.05, float(timeout)))
        try:
            conn.request("GET", req_path, headers={"User-Agent": "PAI-Sidecar/1.0"})
            resp = conn.getresponse()
            body = resp.read(max_bytes) if max_bytes > 0 else b""
            return int(resp.status), body
        finally:
            try:
                conn.close()
            except Exception as exc:
                _log.debug("Ignoring connection close error: %s", exc)

    def is_llama_server_running(self, timeout: float = 0.8) -> bool:
        try:
            base = _validate_loopback_url(self.llama_endpoint)
            status, _ = self._loopback_http_get(
                base, "/health", timeout, max_bytes=4096
            )
            return status == 200
        except Exception:
            return False

    def _fetch_llama_health(self, base: str, timeout: float) -> bool:
        try:
            status, _ = self._loopback_http_get(
                base, "/health", timeout, max_bytes=4096
            )
            return status == 200
        except Exception:
            return False

    def _fetch_llama_slots(self, base: str, timeout: float) -> list[Any]:
        try:
            status, body = self._loopback_http_get(
                base, "/slots", timeout, max_bytes=512 * 1024
            )
            if status != 200:
                return []
            raw = json.loads(body.decode("utf-8", errors="replace"))
            if isinstance(raw, list):
                return raw[:16]
        except Exception:
            return []
        return []

    def _fetch_llama_metrics(self, base: str, timeout: float) -> dict[str, float]:
        try:
            status, body = self._loopback_http_get(
                base, "/metrics", timeout, max_bytes=256 * 1024
            )
            if status != 200:
                return {}
            txt = body.decode("utf-8", errors="replace")
            excerpt: dict[str, float] = {}
            for line in txt.splitlines():
                if not line or line.startswith("#"):
                    continue
                for key in (
                    "llamacpp:kv_cache_usage_ratio",
                    "llamacpp:tokens_predicted_seconds_total",
                    "llamacpp:requests_processing",
                ):
                    if line.startswith(key):
                        parts = line.split()
                        if len(parts) >= 2:
                            try:
                                excerpt[key] = float(parts[-1])
                            except ValueError:
                                pass
            return excerpt
        except Exception:
            return {}

    def get_llama_runtime_telemetry(self, timeout: float = 0.8) -> dict[str, Any]:
        """Polls loopback llama-server `/slots` and `/metrics` in parallel within a shared timeout."""
        out: dict[str, Any] = {"running": False, "slots": [], "metrics_excerpt": {}}
        budget = max(0.05, float(timeout))
        deadline = time.monotonic() + budget
        base = _validate_loopback_url(self.llama_endpoint)
        with self._llama_lock:
            proc = self._llama_proc
        managed_alive = proc is not None and proc.poll() is None

        if managed_alive:
            executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=3, thread_name_prefix="pai_sidecar_probe"
            )
            try:
                fut_health = executor.submit(self._fetch_llama_health, base, budget)
                fut_slots = executor.submit(self._fetch_llama_slots, base, budget)
                fut_metrics = executor.submit(self._fetch_llama_metrics, base, budget)
                remaining = max(0.0, deadline - time.monotonic())
                futs_all: tuple[concurrent.futures.Future[Any], ...] = (
                    fut_health,
                    fut_slots,
                    fut_metrics,
                )
                concurrent.futures.wait(futs_all, timeout=remaining)
                healthy = False
                if fut_health.done() and not fut_health.cancelled():
                    try:
                        healthy = bool(fut_health.result())
                    except Exception:
                        healthy = False
                if not healthy:
                    return out
                out["running"] = True
                if fut_slots.done() and not fut_slots.cancelled():
                    try:
                        slots_val = fut_slots.result()
                        if isinstance(slots_val, list):
                            out["slots"] = slots_val
                    except Exception:
                        out["slots"] = []
                if fut_metrics.done() and not fut_metrics.cancelled():
                    try:
                        metrics_val = fut_metrics.result()
                        if isinstance(metrics_val, dict):
                            out["metrics_excerpt"] = metrics_val
                    except Exception:
                        out["metrics_excerpt"] = {}
                return out
            finally:
                executor.shutdown(wait=False, cancel_futures=True)

        if not self.is_llama_server_running(timeout=budget):
            return out
        out["running"] = True
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            return out
        rem_timeout = max(0.05, remaining)
        executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="pai_sidecar_probe"
        )
        try:
            fut_slots = executor.submit(self._fetch_llama_slots, base, rem_timeout)
            fut_metrics = executor.submit(self._fetch_llama_metrics, base, rem_timeout)
            futs_pair: tuple[concurrent.futures.Future[Any], ...] = (
                fut_slots,
                fut_metrics,
            )
            concurrent.futures.wait(
                futs_pair,
                timeout=max(0.0, deadline - time.monotonic()),
            )
            if fut_slots.done() and not fut_slots.cancelled():
                try:
                    slots_val = fut_slots.result()
                    if isinstance(slots_val, list):
                        out["slots"] = slots_val
                except Exception:
                    out["slots"] = []
            if fut_metrics.done() and not fut_metrics.cancelled():
                try:
                    metrics_val = fut_metrics.result()
                    if isinstance(metrics_val, dict):
                        out["metrics_excerpt"] = metrics_val
                except Exception:
                    out["metrics_excerpt"] = {}
            return out
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    @staticmethod
    def _terminate_llama_proc(proc: subprocess.Popen | None) -> None:
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception as exc:
                    _log.debug("Ignoring lifecycle cleanup error: %s", exc)

    def stop_llama_server(self) -> None:
        with self._llama_lock:
            self._stop_generation += 1
            proc = self._llama_proc
            self._llama_proc = None
            self._loaded_model_path = None
            self._loaded_model_name = None
            self._loaded_mmproj_path = None
            self._loaded_draft_model_path = None
            self._loaded_draft_params = (None, None)
        self._terminate_llama_proc(proc)

    def _gguf_search_dirs(self) -> list[Path]:
        dirs = [get_gguf_models_dir(self.storage_root)]
        for extra in self.extra_roots:
            cand = get_gguf_models_dir(extra)
            if cand not in dirs and cand.is_dir():
                dirs.append(cand)
        fallback = _get_pai_home() / "models" / "gguf"
        if fallback not in dirs and fallback.is_dir():
            dirs.append(fallback)
        for ext_root in self.external_gguf_roots:
            if not ext_root.is_dir() or ingest._is_symlink_or_reparse(str(ext_root)):
                continue
            if ext_root not in dirs:
                dirs.append(ext_root)
        return dirs

    def _image_search_dirs(self) -> list[Path]:
        dirs = [get_image_models_dir(self.storage_root)]
        for extra in self.extra_roots:
            cand = get_image_models_dir(extra)
            if cand not in dirs and cand.is_dir():
                dirs.append(cand)
        fallback = _get_pai_home() / "models" / "image"
        if fallback not in dirs and fallback.is_dir():
            dirs.append(fallback)
        return dirs

    def list_installed_gguf_models(self) -> list[dict[str, Any]]:
        """Scans configured model storage, ~/.pai/models/gguf, and external GGUF roots for GGUF weights."""
        out: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        seen_paths: set[str] = set()
        meta_by_file = {m["filename"].lower(): m for m in BONSAI_MODEL_CATALOG}
        ext_norm_set: set[str] = set()
        for ext_r in self.external_gguf_roots:
            try:
                if ext_r.is_dir() and not ingest._is_symlink_or_reparse(str(ext_r)):
                    ext_norm_set.add(os.path.normcase(str(ext_r.resolve())))
            except OSError:
                continue

        managed_dirs: list[Path] = []
        external_dirs: list[Path] = []
        for gdir in self._gguf_search_dirs():
            if not gdir.is_dir() or ingest._is_symlink_or_reparse(str(gdir)):
                continue
            try:
                is_external = os.path.normcase(str(gdir.resolve())) in ext_norm_set
            except OSError:
                is_external = False
            if is_external:
                external_dirs.append(gdir)
            else:
                managed_dirs.append(gdir)

        def _canonical_path_key(path_val: Path | str) -> str:
            return os.path.normcase(str(self._canonical_model_path(path_val)))

        def _scan_dir_list(dir_list: list[Path], *, is_external: bool) -> None:
            max_depth = 3 if is_external else 1
            for gdir in dir_list:
                gguf_files = _iter_safe_gguf_files(gdir, max_depth=max_depth)
                for bundle in group_gguf_bundles(gguf_files):
                    f = bundle.primary_path
                    if ingest._is_symlink_or_reparse(str(f)):
                        continue
                    gguf_meta = model_resource_manager.inspect_gguf_metadata(f)
                    if is_external and not gguf_meta.get("valid"):
                        continue
                    meta = (
                        meta_by_file.get(f.name.lower())
                        if (not is_external and bundle.shard_count == 1)
                        else None
                    )
                    name = meta["name"] if meta else bundle.base_name
                    norm_name = _normalize_gguf_base_name(name)
                    norm_base = _normalize_gguf_base_name(bundle.base_name)
                    path_key = _canonical_path_key(f)
                    if (
                        path_key in seen_paths
                        or norm_name in seen_names
                        or norm_base in seen_names
                    ):
                        continue
                    seen_paths.add(path_key)
                    seen_names.add(norm_name)
                    seen_names.add(norm_base)

                    raw_bytes = bundle.total_bytes
                    size_gb = round(raw_bytes / (1024**3), 2)
                    file_size_gb = (
                        float(gguf_meta["file_size_gb"])
                        if (bundle.shard_count == 1 and gguf_meta.get("valid"))
                        else round(raw_bytes / (1024**3), 3)
                    )
                    entry: dict[str, Any] = {
                        "name": name,
                        "path": str(f),
                        "size_bytes": raw_bytes,
                        "size_gb": size_gb,
                        "file_size_gb": file_size_gb,
                        "shard_count": bundle.shard_count,
                        "shard_paths": [str(sp) for sp in bundle.shard_paths],
                        "runtime": meta.get("runtime", "llama.cpp")
                        if meta
                        else "llama.cpp",
                        "model_type": "text",
                        "quantization": parse_gguf_quantization(f.name),
                        "is_external": is_external,
                        "external": is_external,
                        "source_root": str(gdir),
                        "mmproj_path": bundle.mmproj_path,
                        "category": (
                            meta.get(
                                "category", "Coding & Agentic Reasoning (Ternary 27B)"
                            )
                            if meta
                            else (
                                "Imported Local GGUF"
                                if is_external
                                else "Local GGUF Model"
                            )
                        ),
                    }
                    if gguf_meta.get("valid"):
                        entry["arch"] = str(gguf_meta.get("arch") or "llama")
                        entry["native_ctx"] = int(gguf_meta.get("native_ctx") or 8192)
                        entry["gguf_name"] = str(
                            gguf_meta.get("name") or bundle.base_name
                        )
                    out.append(entry)

        _scan_dir_list(managed_dirs, is_external=False)

        # Merge externally indexed GGUF models from ~/.pai/gguf_index.json before raw external scan
        try:
            from research import model_hub

            for im in model_hub.LocalGGUFIndexer().list_indexed_models(
                include_fit=False
            ):
                iname = str(im.get("name") or "").strip()
                ipath = str(im.get("path") or "").strip()
                if not iname or not ipath or not Path(ipath).is_file():
                    continue
                if ingest._is_symlink_or_reparse(ipath):
                    continue
                path_key = _canonical_path_key(ipath)
                norm_name = _normalize_gguf_base_name(iname)
                if path_key in seen_paths or norm_name in seen_names:
                    continue
                seen_paths.add(path_key)
                seen_names.add(norm_name)
                raw_mmproj = str(im.get("mmproj_path") or "").strip()
                if raw_mmproj and (
                    not Path(raw_mmproj).is_file()
                    or Path(raw_mmproj).is_symlink()
                    or ingest._is_symlink_or_reparse(raw_mmproj)
                ):
                    raw_mmproj = ""
                im_size_bytes = int(im.get("size_bytes") or 0)
                im_size_gb = float(im.get("size_gb") or 0.0)
                if im_size_bytes <= 0 and im_size_gb > 0.0:
                    im_size_bytes = int(round(im_size_gb * (1024**3)))
                out.append(
                    {
                        "name": iname,
                        "path": ipath,
                        "size_bytes": im_size_bytes,
                        "size_gb": round(im_size_gb, 2),
                        "file_size_gb": im_size_gb,
                        "shard_count": int(im.get("shard_count") or 1),
                        "shard_paths": list(im.get("shard_paths") or [ipath]),
                        "runtime": str(
                            im.get("preferred_runtime")
                            or im.get("runtime")
                            or "llama.cpp"
                        ),
                        "model_type": "text",
                        "category": f"Local GGUF ({im.get('quantization') or 'GGUF'})",
                        "quantization": im.get("quantization") or "GGUF",
                        "arch": str(im.get("arch") or "llama"),
                        "native_ctx": int(im.get("native_ctx") or 8192),
                        "gguf_name": str(im.get("gguf_name") or iname),
                        "mmproj_path": raw_mmproj,
                        "watch_folder": str(im.get("watch_folder") or ""),
                        "source_root": str(im.get("watch_folder") or ""),
                        "is_external": True,
                        "external": True,
                    }
                )
        except Exception as _exc:
            _log.debug("Skipping LocalGGUFIndexer merge: %s", _exc)

        _scan_dir_list(external_dirs, is_external=True)
        return out

    def list_installed_local_image_models(self) -> list[dict[str, Any]]:
        """Scans configured storage & ~/.pai/models/image for diffusion checkpoints."""
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        meta_by_file = {m["filename"].lower(): m for m in LOCAL_IMAGE_MODEL_CATALOG}
        aux_files = {
            "ae.safetensors",
            "clip_l.safetensors",
            "t5xxl_fp8_e4m3fn.safetensors",
            "t5xxl_fp16.safetensors",
        }
        for idir in self._image_search_dirs():
            if not idir.is_dir():
                continue
            for f in sorted(idir.iterdir()):
                if not f.is_file() or ingest._is_symlink_or_reparse(str(f)):
                    continue
                if f.name.lower() in aux_files or f.suffix.lower() not in (
                    ".gguf",
                    ".safetensors",
                    ".ckpt",
                ):
                    continue
                meta = meta_by_file.get(f.name.lower())
                name = meta["name"] if meta else f.stem.lower()
                if name in seen:
                    continue
                seen.add(name)
                size_gb = round(f.stat().st_size / (1024**3), 2)
                out.append(
                    {
                        "name": name,
                        "tag": name,
                        "path": str(f),
                        "size_gb": meta.get("size_gb", size_gb) if meta else size_gb,
                        "runtime": "stable-diffusion.cpp",
                        "model_type": "image",
                        "category": meta.get("category", "Image Synthesis (Local)")
                        if meta
                        else "Image Synthesis (Local)",
                    }
                )
        return out

    def _resolve_configured_draft_model(
        self,
        target_gguf: Path | None,
        explicit_draft_path: Path | None = None,
    ) -> tuple[bool, str, Path | None, float | None, int | None, float | None]:
        """Resolves speculative decoding draft GGUF path and tuning params for target_gguf."""
        if target_gguf is None and explicit_draft_path is None:
            return True, "", None, None, None, None

        saved_ovr: dict[str, Any] = {}
        if target_gguf is not None:
            try:
                import importlib

                try:
                    _cfg_mod: Any = importlib.import_module("research.config")
                except ModuleNotFoundError:
                    _cfg_mod = importlib.import_module("config")
                saved_ovr = _cfg_mod.get_model_load_config(target_gguf.name) or {}
                if not saved_ovr:
                    saved_ovr = _cfg_mod.get_model_load_config(target_gguf.stem) or {}
            except Exception:
                saved_ovr = {}

        draft_path: Path | None = explicit_draft_path
        draft_name_raw = str(saved_ovr.get("draft_model") or "").strip()
        if draft_path is None and not draft_name_raw:
            return True, "", None, None, None, None

        if draft_path is None:
            if (
                ".." in draft_name_raw
                or "/" in draft_name_raw
                or "\\" in draft_name_raw
                or any(ord(ch) < 32 for ch in draft_name_raw)
            ):
                return (
                    False,
                    "Invalid draft model name: path traversal rejected.",
                    None,
                    None,
                    None,
                    None,
                )
            draft_low = draft_name_raw.lower()
            draft_stem = draft_low[:-5] if draft_low.endswith(".gguf") else draft_low
            for entry in self.list_installed_gguf_models():
                e_name = str(entry.get("name") or "").strip().lower()
                e_stem = e_name[:-5] if e_name.endswith(".gguf") else e_name
                if e_name == draft_low or e_stem == draft_stem:
                    cand = Path(str(entry.get("path") or ""))
                    if cand.exists() or cand.is_symlink():
                        draft_path = cand
                        break
            if draft_path is None and target_gguf is not None:
                sibling = target_gguf.parent / draft_name_raw
                if sibling.exists() or sibling.is_symlink():
                    draft_path = sibling
            if draft_path is None:
                return (
                    False,
                    f"Configured draft model '{draft_name_raw}' was not found locally.",
                    None,
                    None,
                    None,
                    None,
                )

        if draft_path.is_symlink() or ingest._is_symlink_or_reparse(str(draft_path)):
            return (
                False,
                "Symlinked draft model path rejected (T52).",
                None,
                None,
                None,
                None,
            )
        if not draft_path.is_file():
            return (
                False,
                f"Configured draft model '{draft_path.name}' is not a regular GGUF file.",
                None,
                None,
                None,
                None,
            )

        if target_gguf is not None and target_gguf.is_file():
            ok_compat, compat_msg = (
                model_resource_manager.check_draft_gguf_compatibility(
                    target_gguf, draft_path
                )
            )
            if not ok_compat:
                return False, compat_msg, None, None, None, None

        try:
            draft_size_gb = max(0.05, draft_path.stat().st_size / (1024**3))
        except OSError:
            draft_size_gb = 0.5

        raw_dmax = saved_ovr.get("draft_max_tokens")
        draft_max_tokens = (
            max(1, min(64, int(raw_dmax)))
            if isinstance(raw_dmax, int) and not isinstance(raw_dmax, bool)
            else model_resource_manager.DEFAULT_DRAFT_MAX_TOKENS
        )
        raw_pmin = saved_ovr.get("draft_p_min")
        draft_p_min = (
            round(max(0.0, min(1.0, float(raw_pmin))), 4)
            if isinstance(raw_pmin, (int, float)) and not isinstance(raw_pmin, bool)
            else model_resource_manager.DEFAULT_DRAFT_P_MIN
        )
        return True, "", draft_path, draft_size_gb, draft_max_tokens, draft_p_min

    def ensure_llama_server(
        self,
        model_path: Path | None = None,
        timeout: float = 45.0,
        mmproj_path: Path | None = None,
        force_restart: bool = False,
        draft_model_path: Path | None = None,
    ) -> tuple[bool, str]:
        """Ensures local llama-server is running on loopback after Gate 3 admission check."""
        parsed = urllib.parse.urlsplit(self.llama_endpoint)
        port = str(parsed.port or 11435)
        canonical_target = (
            self._canonical_model_path(model_path) if model_path is not None else None
        )
        canonical_mmproj = (
            self._canonical_model_path(mmproj_path) if mmproj_path is not None else None
        )
        (
            ok_draft_pre,
            draft_err_pre,
            resolved_draft_pre,
            resolved_draft_size_pre,
            resolved_draft_max_pre,
            resolved_draft_pmin_pre,
        ) = self._resolve_configured_draft_model(
            Path(model_path) if model_path is not None else None,
            explicit_draft_path=Path(draft_model_path)
            if draft_model_path is not None
            else None,
        )
        if not ok_draft_pre:
            return False, draft_err_pre
        canonical_draft = (
            self._canonical_model_path(resolved_draft_pre)
            if resolved_draft_pre is not None
            else None
        )
        desired_draft_params: tuple[int | None, float | None] = (
            (resolved_draft_max_pre, resolved_draft_pmin_pre)
            if resolved_draft_pre is not None
            else (None, None)
        )

        need_force_stop = False
        with self._llama_lock:
            self._starting_count += 1
            if force_restart and self._llama_proc is not None:
                need_force_stop = True
        try:
            if need_force_stop:
                self.stop_llama_server()
            # 1. Check if server is already running & healthy
            if not force_restart and self.is_llama_server_running(timeout=0.8):
                need_switch_stop = False
                with self._llama_lock:
                    if (
                        self._llama_proc is not None
                        and self._llama_proc.poll() is not None
                    ):
                        self._llama_proc = None
                        self._loaded_model_path = None
                        self._loaded_model_name = None
                        self._loaded_mmproj_path = None
                        self._loaded_draft_model_path = None
                        self._loaded_draft_params = (None, None)
                    if canonical_target is None:
                        self._last_llama_used_ts = time.time()
                        return (
                            True,
                            f"llama.cpp sidecar already running on 127.0.0.1:{port}.",
                        )
                    if (
                        self._loaded_model_path == canonical_target
                        and self._loaded_mmproj_path == canonical_mmproj
                        and self._loaded_draft_model_path == canonical_draft
                        and self._loaded_draft_params == desired_draft_params
                    ):
                        self._last_llama_used_ts = time.time()
                        return (
                            True,
                            f"llama.cpp sidecar already running on 127.0.0.1:{port}.",
                        )
                    if self._loaded_model_path is None and self._llama_proc is None:
                        # Re-verify under lock so a concurrent model-switch stop is not misread as external
                        if self.is_llama_server_running(timeout=0.4):
                            return (
                                False,
                                f"External llama-server already running on 127.0.0.1:{port} "
                                f"with an unknown loaded model; stop it before loading '{Path(model_path).name if model_path is not None else 'model'}'.",
                            )
                    else:
                        # Managed server has a different (or unknown) loaded model -> stop before switching
                        need_switch_stop = True
                if need_switch_stop:
                    self.stop_llama_server()

            # 2. If a previously spawned server is still warming up, wait for it instead of double-spawning
            warming_proc: subprocess.Popen | None = None
            need_warming_stop = False
            with self._llama_lock:
                proc = self._llama_proc
                if proc is not None and proc.poll() is None:
                    if (
                        canonical_target is not None
                        and self._loaded_model_path is not None
                        and (
                            self._loaded_model_path != canonical_target
                            or self._loaded_mmproj_path != canonical_mmproj
                            or self._loaded_draft_model_path != canonical_draft
                            or self._loaded_draft_params != desired_draft_params
                        )
                    ):
                        need_warming_stop = True
                    else:
                        warming_proc = proc
                elif proc is not None:
                    self._llama_proc = None
                    self._loaded_model_path = None
                    self._loaded_model_name = None
                    self._loaded_mmproj_path = None
                    self._loaded_draft_model_path = None
                    self._loaded_draft_params = (None, None)
            if need_warming_stop:
                self.stop_llama_server()

            if warming_proc is not None:
                deadline = time.time() + max(5.0, timeout)
                while time.time() < deadline:
                    if self.is_llama_server_running(timeout=0.6):
                        with self._llama_lock:
                            if self._llama_proc is not warming_proc:
                                return False, "llama-server was stopped during startup."
                            self._last_llama_used_ts = time.time()
                        return True, f"Started llama-server on 127.0.0.1:{port}."
                    with self._llama_lock:
                        if self._llama_proc is not warming_proc:
                            return False, "llama-server was stopped during startup."
                        if warming_proc.poll() is not None:
                            self._llama_proc = None
                            self._loaded_model_path = None
                            self._loaded_model_name = None
                            self._loaded_mmproj_path = None
                            self._loaded_draft_model_path = None
                            self._loaded_draft_params = (None, None)
                            break
                    time.sleep(0.5)
                else:
                    timed_out_warming = False
                    with self._llama_lock:
                        if self._llama_proc is warming_proc:
                            timed_out_warming = True
                        else:
                            return False, "llama-server was stopped during startup."
                    if timed_out_warming:
                        self.stop_llama_server()

            # 3. Serialize startup under _llama_startup_lock while keeping _llama_lock
            # strictly for short in-memory state reads/writes (lock order: _llama_startup_lock -> _llama_lock).
            with self._llama_startup_lock:
                existing_proc: subprocess.Popen | None = None
                mismatch_proc: subprocess.Popen | None = None
                with self._llama_lock:
                    if self._llama_proc is not None and self._llama_proc.poll() is None:
                        if canonical_target is None or (
                            self._loaded_model_path == canonical_target
                            and self._loaded_mmproj_path == canonical_mmproj
                            and self._loaded_draft_model_path == canonical_draft
                            and self._loaded_draft_params == desired_draft_params
                        ):
                            existing_proc = self._llama_proc
                        else:
                            self._stop_generation += 1
                            mismatch_proc = self._llama_proc
                            self._llama_proc = None
                            self._loaded_model_path = None
                            self._loaded_model_name = None
                            self._loaded_mmproj_path = None
                            self._loaded_draft_model_path = None
                            self._loaded_draft_params = (None, None)
                    elif self._llama_proc is not None:
                        self._llama_proc = None
                        self._loaded_model_path = None
                        self._loaded_model_name = None
                        self._loaded_mmproj_path = None
                        self._loaded_draft_model_path = None
                        self._loaded_draft_params = (None, None)
                    start_gen = self._stop_generation

                if mismatch_proc is not None:
                    self._terminate_llama_proc(mismatch_proc)

                if existing_proc is None:
                    target_gguf = Path(model_path) if model_path is not None else None
                    target_mmproj = Path(mmproj_path) if mmproj_path else None
                    if target_gguf is None:
                        installed = self.list_installed_gguf_models()
                        if not installed:
                            return False, "No GGUF model installed."
                        target_gguf = Path(installed[0]["path"])
                        if target_mmproj is None and installed[0].get("mmproj_path"):
                            target_mmproj = Path(str(installed[0]["mmproj_path"]))
                    canonical_target = self._canonical_model_path(target_gguf)
                    canonical_mmproj = (
                        self._canonical_model_path(target_mmproj)
                        if target_mmproj is not None
                        else None
                    )
                    target_draft = resolved_draft_pre
                    draft_size_gb = resolved_draft_size_pre
                    draft_max_tokens = resolved_draft_max_pre
                    draft_p_min = resolved_draft_pmin_pre
                    if model_path is None:
                        (
                            ok_draft_post,
                            draft_err_post,
                            target_draft,
                            draft_size_gb,
                            draft_max_tokens,
                            draft_p_min,
                        ) = self._resolve_configured_draft_model(
                            target_gguf,
                            explicit_draft_path=Path(draft_model_path)
                            if draft_model_path is not None
                            else None,
                        )
                        if not ok_draft_post:
                            return False, draft_err_post
                        canonical_draft = (
                            self._canonical_model_path(target_draft)
                            if target_draft is not None
                            else None
                        )
                        desired_draft_params = (
                            (draft_max_tokens, draft_p_min)
                            if target_draft is not None
                            else (None, None)
                        )

                    is_ternary = "ptq1" in target_gguf.name.lower()
                    bin_path = find_llama_server_binary(ternary_fork=is_ternary)
                    if bin_path is None:
                        return False, (
                            f"llama-server executable not found for {'PrismML ternary' if is_ternary else 'llama.cpp'}. "
                            "Install a GGUF model from Model Manager to auto-provision llama-server."
                        )

                    ok_bundle, bundle_err, bundle_bytes, _bundle_shards = (
                        resolve_gguf_bundle_for_load(target_gguf, target_mmproj)
                    )
                    if not ok_bundle:
                        return False, bundle_err

                    size_gb = max(1.0, bundle_bytes / (1024**3))
                    # Pre-inference memory reclaim: evict idle Ollama models & trim buffers before checking admission
                    try:
                        from research.sidecar_memory_hooks import (
                            prepare_memory_for_engine_hook,
                        )

                        prepare_memory_for_engine_hook(
                            "llama.cpp",
                            sidecar_mgr=self,
                            target_model=target_gguf.name,
                        )
                    except Exception as exc:
                        _log.debug("Ignoring memory hook error: %s", exc)

                    adm = check_runtime_admission(
                        target_gguf.name,
                        size_gb,
                        gguf_path=target_gguf,
                        draft_model_name=target_draft.name
                        if target_draft is not None
                        else None,
                        draft_size_gb=draft_size_gb,
                        draft_gguf_path=target_draft,
                    )
                    if not adm["allowed"]:
                        return False, adm["reason"]

                    with self._llama_lock:
                        if self._stop_generation != start_gen:
                            return False, "llama-server was stopped during startup."
                        if (
                            self._llama_proc is not None
                            and self._llama_proc.poll() is None
                        ):
                            if (
                                self._loaded_model_path == canonical_target
                                and self._loaded_mmproj_path == canonical_mmproj
                                and self._loaded_draft_model_path == canonical_draft
                                and self._loaded_draft_params == desired_draft_params
                            ):
                                existing_proc = self._llama_proc
                        elif self._llama_proc is not None:
                            self._llama_proc = None
                            self._loaded_model_path = None
                            self._loaded_model_name = None
                            self._loaded_mmproj_path = None
                            self._loaded_draft_model_path = None
                            self._loaded_draft_params = (None, None)

                if existing_proc is None:
                    kv_dtype = str(adm.get("kv_dtype") or "q8_0")
                    kv_cache_k = str(adm.get("kv_cache_k") or kv_dtype)
                    kv_cache_v = str(adm.get("kv_cache_v") or kv_dtype)
                    flash_attn_flag = (
                        "on" if adm.get("flash_attention", True) else "off"
                    )
                    phys_threads = int(
                        adm.get("n_threads")
                        or max(2, min(8, (os.cpu_count() or 4) // 2))
                    )
                    cmd = [
                        str(bin_path),
                        "-m",
                        str(target_gguf),
                        "--host",
                        "127.0.0.1",
                        "--port",
                        port,
                        "--ctx-size",
                        str(adm["recommended_ctx_size"]),
                        "--min-p",
                        "0.0",
                        "-ngl",
                        str(adm["recommended_gpu_layers"]),
                        "--flash-attn",
                        flash_attn_flag,
                        "--cache-type-k",
                        kv_cache_k,
                        "--cache-type-v",
                        kv_cache_v,
                        "--threads",
                        str(phys_threads),
                        "--reasoning-budget",
                        "512",
                    ]
                    if target_mmproj is not None:
                        cmd.extend(["--mmproj", str(target_mmproj)])
                    if adm.get("kv_on_gpu") is False:
                        cmd.append("--no-kv-offload")
                    if adm.get("cache_ram_mb"):
                        cmd.extend(["--cache-ram", str(int(adm["cache_ram_mb"]))])
                    if adm.get("fit_target_mb"):
                        cmd.extend(["--fit-target", str(int(adm["fit_target_mb"]))])
                    if target_draft is not None:
                        eff_draft_max = (
                            draft_max_tokens
                            if draft_max_tokens is not None
                            else int(
                                adm.get(
                                    "draft_max_tokens",
                                    model_resource_manager.DEFAULT_DRAFT_MAX_TOKENS,
                                )
                            )
                        )
                        eff_draft_pmin = (
                            draft_p_min
                            if draft_p_min is not None
                            else float(
                                adm.get(
                                    "draft_p_min",
                                    model_resource_manager.DEFAULT_DRAFT_P_MIN,
                                )
                            )
                        )
                        cmd.extend(
                            [
                                "--model-draft",
                                str(target_draft),
                                "--draft-max",
                                str(eff_draft_max),
                                "--draft-p-min",
                                f"{eff_draft_pmin:g}",
                            ]
                        )
                    try:
                        proc = subprocess.Popen(
                            cmd,
                            **no_window_kwargs(
                                {
                                    "stdin": subprocess.DEVNULL,
                                    "stdout": subprocess.DEVNULL,
                                    "stderr": subprocess.DEVNULL,
                                }
                            ),
                        )
                    except Exception as exc:
                        with self._llama_lock:
                            if self._stop_generation == start_gen:
                                self._llama_proc = None
                                self._loaded_model_path = None
                                self._loaded_model_name = None
                                self._loaded_mmproj_path = None
                                self._loaded_draft_model_path = None
                                self._loaded_draft_params = (None, None)
                        return False, f"Failed to launch llama-server: {exc}"

                    stopped_during_popen = False
                    with self._llama_lock:
                        if self._stop_generation != start_gen:
                            stopped_during_popen = True
                        else:
                            self._llama_proc = proc
                            self._loaded_model_path = canonical_target
                            self._loaded_model_name = (
                                target_gguf.name if target_gguf is not None else ""
                            )
                            self._loaded_mmproj_path = canonical_mmproj
                            self._loaded_draft_model_path = canonical_draft
                            self._loaded_draft_params = desired_draft_params
                            self._last_llama_used_ts = time.time()
                    if stopped_during_popen:
                        self._terminate_llama_proc(proc)
                        return False, "llama-server was stopped during startup."
                    self._start_idle_reaper()
                    ready_msg = (
                        f"Started llama-server on 127.0.0.1:{port} "
                        f"({adm['fit_mode']}, ngl={adm['recommended_gpu_layers']}, ctx={adm['recommended_ctx_size']})."
                    )
                else:
                    proc = existing_proc
                    ready_msg = f"Started llama-server on 127.0.0.1:{port}."

            # 4. Poll readiness without holding _llama_lock across sleeps/HTTP probes
            deadline = time.time() + max(5.0, timeout)
            while time.time() < deadline:
                if self.is_llama_server_running(timeout=0.6):
                    with self._llama_lock:
                        if self._llama_proc is not proc:
                            return False, "llama-server was stopped during startup."
                        self._last_llama_used_ts = time.time()
                    return True, ready_msg
                with self._llama_lock:
                    if self._llama_proc is not proc:
                        return False, "llama-server was stopped during startup."
                    if proc.poll() is not None:
                        self._llama_proc = None
                        self._loaded_model_path = None
                        self._loaded_model_name = None
                        self._loaded_mmproj_path = None
                        self._loaded_draft_model_path = None
                        self._loaded_draft_params = (None, None)
                        return (
                            False,
                            "llama-server exited during startup (check model compatibility / RAM).",
                        )
                time.sleep(0.5)
            timed_out_proc = False
            with self._llama_lock:
                if self._llama_proc is proc:
                    timed_out_proc = True
            if timed_out_proc:
                self.stop_llama_server()
            return False, "Timed out waiting for llama-server loopback readiness."
        finally:
            with self._llama_lock:
                self._starting_count = max(0, self._starting_count - 1)
