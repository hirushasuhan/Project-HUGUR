"""Internal downloader submodule for research/model_hub.py."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from research import (
    ingest,
    internet_service,
)
from research._model_hub_pkg.catalog import (
    DOWNLOAD_CHUNK_BYTES,
    _atomic_write_json,
    _get_pai_home,
    get_download_queue_path,
)
from research._model_hub_pkg.indexer import (
    LocalGGUFIndexer,
    _validate_watch_folder_path,
)
from research._model_hub_pkg.search import _build_hub_opener, validate_hub_url

# ---------------------------------------------------------------------------
# Resumable Multi-File Download Manager (HTTP Range + SHA-256 + SSE)
# ---------------------------------------------------------------------------


_log = logging.getLogger("research.model_hub")

ALLOWED_DOWNLOAD_EXTENSIONS: tuple[str, ...] = (".gguf",)

_MAX_HUB_QUEUE_SUBSCRIBERS = 8


def _validate_download_path_syntax(path_str: str) -> str | None:
    """Validate download destination path syntax; return an error string or None."""
    if not path_str or not path_str.strip():
        return "Download target directory cannot be empty."
    if any(ord(c) < 32 for c in path_str):
        return "Control characters rejected in download target directory."
    if ingest.has_ads_colon(path_str):
        return "Alternate data stream path rejected in download target directory."
    norm_parts = [
        pt for pt in path_str.replace("\\", "/").split("/") if pt not in ("", ".")
    ]
    for pt in norm_parts:
        if len(pt) == 2 and pt[1] == ":" and pt[0].isalpha():
            continue
        if pt == "..":
            return "Path traversal component rejected in download target directory."
        if ingest.is_reserved_device_name(pt):
            return "Reserved device name rejected in download target directory."
    return None


def _sanitize_download_filename(filename: str) -> str:
    raw = str(filename or "").strip()
    if (
        not raw
        or any(ord(c) < 32 for c in raw)
        or "/" in raw
        or "\\" in raw
        or ":" in raw
    ):
        raise ValueError(f"Invalid download filename: {filename!r}")
    base = Path(raw).name.strip()
    if not base or base in (".", "..") or base.startswith("."):
        raise ValueError(f"Invalid or hidden download filename rejected: {filename!r}")
    if ingest.is_reserved_device_name(base) or ingest.has_ads_colon(base):
        raise ValueError(f"Reserved filename rejected: {filename!r}")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", base):
        base = re.sub(r"[^A-Za-z0-9._-]+", "_", base)
    if not base or base.startswith("."):
        raise ValueError(f"Invalid or hidden download filename rejected: {filename!r}")
    ext = Path(base).suffix.lower()
    if ext not in ALLOWED_DOWNLOAD_EXTENSIONS or base.lower() == ext:
        raise ValueError(
            f"Unsupported download file extension for {filename!r}; "
            f"allowed: {', '.join(ALLOWED_DOWNLOAD_EXTENSIONS)}"
        )
    return base


class HubDownloadManager:
    """Resumable multi-file GGUF/mmproj download queue with HTTP Range resume, SHA-256 verification, and SSE events."""

    def __init__(
        self,
        *,
        queue_path: Path | None = None,
        storage_root_fn: Callable[[], Path] | None = None,
        internet_enabled_fn: Callable[[], bool] | None = None,
        indexer: LocalGGUFIndexer | None = None,
        allow_private_for_tests: bool = False,
        max_subscribers: int = _MAX_HUB_QUEUE_SUBSCRIBERS,
    ) -> None:
        self._queue_path = queue_path
        self._storage_root_fn = storage_root_fn
        self._internet_enabled_fn = (
            internet_enabled_fn or internet_service.is_internet_enabled
        )
        self._indexer = indexer
        self._allow_private = bool(allow_private_for_tests)
        self._max_subscribers = max(1, int(max_subscribers))
        self._lock = threading.RLock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._controls: dict[str, dict[str, threading.Event]] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._restart_requested: set[str] = set()
        self._subscribers: list[queue.Queue] = []
        self._load_queue()

    def _get_queue_path(self) -> Path:
        return (
            self._queue_path
            if self._queue_path is not None
            else get_download_queue_path()
        )

    def _get_storage_root(self) -> Path:
        if callable(self._storage_root_fn):
            return Path(self._storage_root_fn())
        return _get_pai_home() / "models"

    def _get_default_target_dir_path(self) -> Path:
        return self._get_storage_root() / "gguf"

    def _get_allowed_target_roots(self) -> list[tuple[Path, Path]]:
        """Return deduplicated (raw_root, resolved_root) pairs for approved model roots."""
        candidates: list[Path] = [self._get_storage_root()]
        if self._indexer is not None:
            try:
                for wf in self._indexer.list_watch_folders() or []:
                    wf_str = str(wf.get("path") or "").strip()
                    if not wf_str:
                        continue
                    ok, _err, wf_res = _validate_watch_folder_path(wf_str)
                    if ok and wf_res is not None:
                        candidates.append(Path(wf_str))
            except Exception as exc:
                _log.debug("Ignoring download folder/queue error: %s", exc)

        roots: list[tuple[Path, Path]] = []
        seen: set[str] = set()
        for cand in candidates:
            try:
                raw_expanded = Path(os.path.expanduser(str(cand)))
                if os.path.lexists(str(raw_expanded)) and ingest._is_symlink_or_reparse(
                    str(raw_expanded)
                ):
                    continue
                resolved = raw_expanded.resolve()
                if os.path.lexists(str(resolved)) and ingest._is_symlink_or_reparse(
                    str(resolved)
                ):
                    continue
                key = os.path.normcase(os.path.normpath(str(resolved)))
                if key not in seen:
                    seen.add(key)
                    roots.append((raw_expanded, resolved))
            except OSError:
                continue
        return roots

    @staticmethod
    def _has_symlink_ancestor_between(
        root_raw: Path,
        root_res: Path,
        raw_target: Path,
        resolved_target: Path,
    ) -> bool:
        """Return True if raw_target or any component from matched root down to target is a symlink/reparse."""
        try:
            if os.path.lexists(str(raw_target)) and ingest._is_symlink_or_reparse(
                str(raw_target)
            ):
                return True
        except OSError:
            return True

        raw_norm = Path(os.path.abspath(str(raw_target)))
        root_raw_norm = Path(os.path.abspath(str(root_raw)))
        root_res_norm = Path(os.path.abspath(str(root_res)))

        matched_base: Path | None = None
        rel_parts: tuple[str, ...] = ()
        for base_cand in (root_res_norm, root_raw_norm):
            try:
                rel_parts = raw_norm.relative_to(base_cand).parts
                matched_base = base_cand
                break
            except ValueError:
                continue

        if matched_base is not None:
            cur = matched_base
            for part in rel_parts:
                cur = cur / part
                try:
                    if os.path.lexists(str(cur)) and ingest._is_symlink_or_reparse(
                        str(cur)
                    ):
                        return True
                except OSError:
                    return True
        else:
            # raw_norm may differ lexically from root_res_norm/root_raw_norm either
            # because it traverses an external symlink/reparse point (must reject)
            # or because of a non-symlink OS path alias such as a Windows 8.3 short
            # name (e.g. RUNNER~1 vs runneradmin). Walk every existing ancestor of
            # raw_norm outside the approved root's own ancestor chain and reject if
            # any component is a symlink or reparse point.
            root_ancestors = {
                os.path.normcase(str(anc))
                for base in (root_raw_norm, root_res_norm)
                for anc in (base, *base.parents)
            }
            for anc in (raw_norm, *raw_norm.parents):
                if os.path.normcase(str(anc)) in root_ancestors:
                    break
                try:
                    if os.path.lexists(str(anc)) and ingest._is_symlink_or_reparse(
                        str(anc)
                    ):
                        return True
                except OSError:
                    return True

        try:
            res_parts = resolved_target.relative_to(root_res).parts
        except ValueError:
            return True
        cur_res = root_res
        for part in res_parts:
            cur_res = cur_res / part
            try:
                if os.path.lexists(str(cur_res)) and ingest._is_symlink_or_reparse(
                    str(cur_res)
                ):
                    return True
            except OSError:
                return True

        return False

    def validate_target_dir(
        self, target_dir: str | None
    ) -> tuple[bool, str, Path | None]:
        """Validate target_dir against approved model storage roots and watch folders without creating directories."""
        if target_dir is None:
            raw_storage = self._get_storage_root()
            raw_default = self._get_default_target_dir_path()
            try:
                storage_res = raw_storage.resolve()
                default_res = raw_default.resolve()
            except OSError as exc:
                return False, f"Invalid default download directory: {exc}", None
            if os.path.lexists(str(raw_storage)) and ingest._is_symlink_or_reparse(
                str(raw_storage)
            ):
                return (
                    False,
                    "Symlink or reparse point model storage root rejected.",
                    None,
                )
            if self._has_symlink_ancestor_between(
                raw_storage, storage_res, raw_default, default_res
            ):
                return (
                    False,
                    "Symlink or reparse point rejected in default download directory.",
                    None,
                )
            return True, "", default_res

        if not isinstance(target_dir, str):
            return False, "Download target directory must be a string.", None

        raw = target_dir.strip()
        if not raw:
            return self.validate_target_dir(None)

        syntax_err = _validate_download_path_syntax(raw)
        if syntax_err is not None:
            return False, syntax_err, None

        raw_path = Path(os.path.expanduser(raw))
        if not raw_path.is_absolute():
            return False, "Download target directory must be an absolute path.", None

        if os.path.lexists(str(raw_path)) and ingest._is_symlink_or_reparse(
            str(raw_path)
        ):
            return False, "Symlinked target download directory rejected.", None

        try:
            resolved = raw_path.resolve()
        except OSError as exc:
            return False, f"Invalid download target directory: {exc}", None

        allowed_roots = self._get_allowed_target_roots()
        matched_pair: tuple[Path, Path] | None = None
        for root_raw, root_res in allowed_roots:
            try:
                if resolved.is_relative_to(root_res):
                    matched_pair = (root_raw, root_res)
                    break
            except (ValueError, OSError):
                continue

        if matched_pair is None:
            return (
                False,
                "Access denied: target_dir is outside approved model storage roots and watch folders.",
                None,
            )

        root_raw, root_res = matched_pair
        if self._has_symlink_ancestor_between(root_raw, root_res, raw_path, resolved):
            return (
                False,
                "Symlink or reparse point ancestor rejected in target download directory.",
                None,
            )

        return True, "", resolved

    def _load_queue(self) -> None:
        p = self._get_queue_path()
        if not p.is_file():
            return
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list):
                for job in data:
                    if isinstance(job, dict) and job.get("job_id"):
                        # Any job that was mid-download when app closed becomes paused (resumable!)
                        if job.get("status") in ("downloading", "verifying"):
                            job["status"] = "paused"
                        self._jobs[str(job["job_id"])] = job
        except Exception as exc:
            _log.debug("Ignoring download queue persistence error: %s", exc)

    def _save_queue(self) -> None:
        try:
            with self._lock:
                jobs_list = list(self._jobs.values())
            _atomic_write_json(self._get_queue_path(), jobs_list)
        except Exception as exc:
            _log.debug("Ignoring download queue persistence error: %s", exc)

    def subscribe(self) -> queue.Queue | None:
        with self._lock:
            if len(self._subscribers) >= self._max_subscribers:
                return None
            q: queue.Queue = queue.Queue(maxsize=128)
            self._subscribers.append(q)
            return q

    def unsubscribe(self, q: queue.Queue | None) -> None:
        if q is None:
            return
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def active_subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def _emit_event(
        self,
        event_type: str,
        job: dict[str, Any],
        extra: dict[str, Any] | None = None,
    ) -> None:
        payload = {
            "type": event_type,
            "job": self._public_job(job),
            "ts": time.time(),
        }
        if extra:
            payload.update(extra)
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(payload)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except Exception as exc:
                    _log.debug("Ignoring download subscriber/index error: %s", exc)

    @staticmethod
    def _public_job(job: dict[str, Any]) -> dict[str, Any]:
        return json.loads(json.dumps(job))

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            jobs = [self._public_job(j) for j in self._jobs.values()]
        jobs.sort(key=lambda j: float(j.get("created_at", 0.0)), reverse=True)
        return jobs

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            j = self._jobs.get(job_id)
            return self._public_job(j) if j else None

    def enqueue(
        self,
        *,
        model_id: str,
        files: Sequence[dict[str, Any]],
        registry: str = "huggingface",
        quantization: str = "",
        runtime: str = "llama.cpp",
        target_dir: str | None = None,
        auto_start: bool = True,
    ) -> dict[str, Any]:
        if not self._internet_enabled_fn():
            return {
                "success": False,
                "error": "Internet access is disabled (Air-Gap Mode).",
            }
        if not model_id or not files:
            return {
                "success": False,
                "error": "model_id and at least one file are required.",
            }

        ok_dir, dir_err, dest_res = self.validate_target_dir(target_dir)
        if not ok_dir or dest_res is None:
            return {
                "success": False,
                "error": dir_err or "Invalid target download directory.",
            }

        prepared_files: list[dict[str, Any]] = []
        total_bytes = 0
        for f in files:
            url = str(f.get("url") or "").strip()
            try:
                validate_hub_url(url, allow_private=self._allow_private)
            except Exception as exc:
                return {
                    "success": False,
                    "error": f"URL rejected by security policy: {exc}",
                }
            try:
                safe_name = _sanitize_download_filename(
                    str(f.get("filename") or Path(urllib.parse.urlsplit(url).path).name)
                )
            except ValueError as exc:
                return {"success": False, "error": str(exc)}
            raw_final = dest_res / safe_name
            if os.path.lexists(str(raw_final)) and ingest._is_symlink_or_reparse(
                str(raw_final)
            ):
                return {
                    "success": False,
                    "error": "Symlink or reparse point rejected at download destination.",
                }
            final_path = raw_final.resolve()
            if not final_path.is_relative_to(dest_res):
                return {
                    "success": False,
                    "error": "Path traversal rejected in download destination.",
                }
            part_path = final_path.with_name(final_path.name + ".part")
            if os.path.lexists(str(part_path)) and ingest._is_symlink_or_reparse(
                str(part_path)
            ):
                return {
                    "success": False,
                    "error": "Symlink or reparse point rejected at partial download path.",
                }
            sz = max(0, int(f.get("size_bytes") or 0))
            total_bytes += sz
            prepared_files.append(
                {
                    "filename": safe_name,
                    "url": url,
                    "size_bytes": sz,
                    "downloaded_bytes": part_path.stat().st_size
                    if part_path.is_file()
                    else 0,
                    "sha256_expected": str(
                        f.get("sha256") or f.get("sha256_expected") or ""
                    )
                    .strip()
                    .lower(),
                    "sha256_actual": "",
                    "sha256_verified": False,
                    "is_mmproj": bool(
                        f.get("is_mmproj") or "mmproj" in safe_name.lower()
                    ),
                    "part_path": str(part_path),
                    "final_path": str(final_path),
                    "status": "queued",
                    "error": "",
                }
            )

        dest_res.mkdir(parents=True, exist_ok=True)

        job_id = f"dl-{uuid.uuid4().hex[:10]}"
        now = time.time()
        job: dict[str, Any] = {
            "job_id": job_id,
            "model_id": model_id.strip(),
            "registry": registry,
            "quantization": quantization,
            "runtime": runtime if runtime in ("llama.cpp", "ollama") else "llama.cpp",
            "target_dir": str(dest_res),
            "status": "queued",
            "files": prepared_files,
            "total_bytes": total_bytes,
            "downloaded_bytes": sum(f["downloaded_bytes"] for f in prepared_files),
            "progress_pct": 0.0,
            "speed_bps": 0,
            "error": "",
            "created_at": now,
            "updated_at": now,
        }

        with self._lock:
            self._jobs[job_id] = job
            self._controls[job_id] = {
                "pause": threading.Event(),
                "cancel": threading.Event(),
            }
        self._save_queue()
        self._emit_event("queued", job)

        if auto_start:
            self._start_worker(job_id)

        return {"success": True, "job": self._public_job(job)}

    def _start_worker(self, job_id: str) -> None:
        with self._lock:
            existing = self._threads.get(job_id)
            if existing is not None and existing.is_alive():
                return
            ctrl = {"pause": threading.Event(), "cancel": threading.Event()}
            self._controls[job_id] = ctrl
            t = threading.Thread(
                target=self._run_job,
                args=(job_id, ctrl),
                name=f"hub-dl-{job_id}",
                daemon=True,
            )
            self._threads[job_id] = t
            t.start()

    def pause(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return {"success": False, "error": "Download job not found."}
            self._restart_requested.discard(job_id)
            ctrl = self._controls.setdefault(
                job_id, {"pause": threading.Event(), "cancel": threading.Event()}
            )
            ctrl["pause"].set()
            if job["status"] in ("queued", "downloading"):
                job["status"] = "paused"
                job["updated_at"] = time.time()
                self._save_queue()
                self._emit_event("paused", job)
            return {"success": True, "job": self._public_job(job)}

    def resume(self, job_id: str) -> dict[str, Any]:
        if not self._internet_enabled_fn():
            return {
                "success": False,
                "error": "Internet access is disabled (Air-Gap Mode).",
            }
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return {"success": False, "error": "Download job not found."}
            if job["status"] == "completed":
                return {"success": True, "job": self._public_job(job)}
            job["status"] = "queued"
            job["error"] = ""
            job["updated_at"] = time.time()
            self._save_queue()

            existing = self._threads.get(job_id)
            if existing is not None and existing.is_alive():
                ctrl = self._controls.get(job_id)
                if ctrl is not None and not ctrl["cancel"].is_set():
                    ctrl["pause"].clear()
                self._restart_requested.add(job_id)
            else:
                self._restart_requested.discard(job_id)
                self._start_worker(job_id)
            return {"success": True, "job": self._public_job(job)}

    def cancel(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return {"success": False, "error": "Download job not found."}
            self._restart_requested.discard(job_id)
            ctrl = self._controls.setdefault(
                job_id, {"pause": threading.Event(), "cancel": threading.Event()}
            )
            ctrl["cancel"].set()
            job["status"] = "cancelled"
            job["updated_at"] = time.time()
            # Clean up partial .part files on explicit cancel
            for f in job.get("files", []):
                pp = Path(f.get("part_path", ""))
                if pp.is_file() and pp.name.endswith(".part"):
                    try:
                        pp.unlink()
                    except OSError:
                        pass
            self._save_queue()
            self._emit_event("cancelled", job)
            return {"success": True, "job": self._public_job(job)}

    def remove(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return {"success": False, "error": "Download job not found."}
            if job["status"] in ("downloading", "verifying"):
                return {
                    "success": False,
                    "error": "Pause or cancel active download before removing.",
                }
            self._restart_requested.discard(job_id)
            self._jobs.pop(job_id, None)
            self._controls.pop(job_id, None)
            self._save_queue()
        return {"success": True, "removed": job_id}

    def wait_for_job(self, job_id: str, timeout: float = 30.0) -> dict[str, Any] | None:
        """Helper for tests and synchronous callers to await a worker thread."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            with self._lock:
                t = self._threads.get(job_id)
            if t is None:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                break
            t.join(timeout=remaining)
            with self._lock:
                next_t = self._threads.get(job_id)
            if next_t is None or (next_t is t and not t.is_alive()):
                break
        return self.get_job(job_id)

    def _recalc_job_progress(self, job: dict[str, Any]) -> None:
        total = sum(
            max(int(f.get("size_bytes") or 0), int(f.get("downloaded_bytes") or 0))
            for f in job["files"]
        )
        dl = sum(int(f.get("downloaded_bytes") or 0) for f in job["files"])
        job["total_bytes"] = total
        job["downloaded_bytes"] = dl
        job["progress_pct"] = round((dl / total) * 100.0, 2) if total > 0 else 0.0
        job["updated_at"] = time.time()

    def _run_job(
        self, job_id: str, ctrl: dict[str, threading.Event] | None = None
    ) -> None:
        job: dict[str, Any] | None = None
        try:
            with self._lock:
                job = self._jobs.get(job_id)
                if not job:
                    return
                if ctrl is None:
                    ctrl = self._controls.setdefault(
                        job_id,
                        {"pause": threading.Event(), "cancel": threading.Event()},
                    )
                if ctrl["cancel"].is_set():
                    return
                if ctrl["pause"].is_set():
                    job["status"] = "paused"
                    job["updated_at"] = time.time()
                    should_pause = True
                else:
                    job["status"] = "downloading"
                    job["error"] = ""
                    job["updated_at"] = time.time()
                    should_pause = False
            if should_pause:
                self._save_queue()
                self._emit_event("paused", job)
                return
            self._save_queue()
            self._emit_event("started", job)

            for f in job["files"]:
                if f.get("status") == "completed" and Path(f["final_path"]).is_file():
                    continue
                if ctrl["cancel"].is_set():
                    return
                if ctrl["pause"].is_set():
                    with self._lock:
                        if ctrl["cancel"].is_set():
                            return
                        if ctrl["pause"].is_set():
                            job["status"] = "paused"
                            job["updated_at"] = time.time()
                            should_pause = True
                        else:
                            job["status"] = "downloading"
                            job["updated_at"] = time.time()
                            self._restart_requested.discard(job_id)
                            should_pause = False
                    if should_pause:
                        self._save_queue()
                        self._emit_event("paused", job)
                        return

                if not self._internet_enabled_fn():
                    raise PermissionError(
                        "Internet access disabled during download (Air-Gap Mode)."
                    )

                url = f["url"]
                validate_hub_url(url, allow_private=self._allow_private)

                part_path = Path(f["part_path"])
                final_path = Path(f["final_path"])
                part_path.parent.mkdir(parents=True, exist_ok=True)

                existing_offset = part_path.stat().st_size if part_path.is_file() else 0
                headers = {"User-Agent": "HUGUR-ModelHub/1.5"}
                if existing_offset > 0:
                    headers["Range"] = f"bytes={existing_offset}-"

                req = urllib.request.Request(url, headers=headers, method="GET")
                f["status"] = "downloading"
                last_emit = 0.0
                speed_t0 = time.time()
                speed_bytes = 0

                opener = _build_hub_opener(allow_private=self._allow_private)
                with opener.open(req, timeout=30.0) as resp:
                    status_code = getattr(resp, "status", 200)
                    resp_headers = getattr(resp, "headers", {}) or {}
                    content_len_raw = resp_headers.get("Content-Length")
                    content_len = (
                        int(content_len_raw)
                        if content_len_raw and str(content_len_raw).isdigit()
                        else 0
                    )

                    if status_code == 206 and existing_offset > 0:
                        mode = "ab"
                        if content_len > 0:
                            f["size_bytes"] = existing_offset + content_len
                    else:
                        # Server did not honor Range or fresh download: start cleanly from byte 0
                        existing_offset = 0
                        mode = "wb"
                        if content_len > 0:
                            f["size_bytes"] = content_len

                    f["downloaded_bytes"] = existing_offset
                    self._recalc_job_progress(job)

                    with part_path.open(mode) as out_fp:
                        while True:
                            if ctrl["cancel"].is_set():
                                return
                            if ctrl["pause"].is_set():
                                out_fp.flush()
                                with self._lock:
                                    if ctrl["cancel"].is_set():
                                        return
                                    if ctrl["pause"].is_set():
                                        f["status"] = "paused"
                                        job["status"] = "paused"
                                        self._recalc_job_progress(job)
                                        should_pause = True
                                    else:
                                        f["status"] = "downloading"
                                        job["status"] = "downloading"
                                        job["updated_at"] = time.time()
                                        self._restart_requested.discard(job_id)
                                        should_pause = False
                                if should_pause:
                                    self._save_queue()
                                    self._emit_event("paused", job)
                                    return
                            elif job.get("status") == "queued":
                                with self._lock:
                                    if ctrl["cancel"].is_set():
                                        return
                                    if not ctrl["pause"].is_set() and (
                                        job.get("status") == "queued"
                                    ):
                                        f["status"] = "downloading"
                                        job["status"] = "downloading"
                                        job["updated_at"] = time.time()
                                        self._restart_requested.discard(job_id)

                            chunk = resp.read(DOWNLOAD_CHUNK_BYTES)
                            if not chunk:
                                break
                            out_fp.write(chunk)
                            f["downloaded_bytes"] += len(chunk)
                            speed_bytes += len(chunk)

                            now = time.time()
                            if (now - last_emit) >= 0.25:
                                dt = max(0.05, now - speed_t0)
                                with self._lock:
                                    job["speed_bps"] = int(speed_bytes / dt)
                                    self._recalc_job_progress(job)
                                self._emit_event(
                                    "progress", job, {"filename": f["filename"]}
                                )
                                last_emit = now

                if ctrl["cancel"].is_set():
                    return

                # SHA-256 verification before promoting .part -> final_path
                with self._lock:
                    f["status"] = "verifying"
                    job["status"] = "verifying"
                    self._recalc_job_progress(job)
                self._emit_event("verifying", job, {"filename": f["filename"]})

                hasher = hashlib.sha256()
                magic_prefix = b""
                with part_path.open("rb") as verify_fp:
                    while True:
                        buf = verify_fp.read(1024 * 1024)
                        if not buf:
                            break
                        if len(magic_prefix) < 4:
                            magic_prefix += buf[: 4 - len(magic_prefix)]
                        hasher.update(buf)
                actual_sha = hasher.hexdigest().lower()
                f["sha256_actual"] = actual_sha
                expected_sha = str(f.get("sha256_expected") or "").strip().lower()
                if expected_sha and actual_sha != expected_sha:
                    # Reject corrupt download — remove .part and fail closed
                    try:
                        part_path.unlink()
                    except OSError:
                        pass
                    raise ValueError(
                        f"SHA-256 verification failed for {f['filename']} "
                        f"(expected {expected_sha[:12]}..., got {actual_sha[:12]}...)."
                    )

                if final_path.suffix.lower() == ".gguf" and magic_prefix != b"GGUF":
                    try:
                        part_path.unlink()
                    except OSError:
                        pass
                    raise ValueError(
                        f"Invalid GGUF magic header for {f['filename']} "
                        "(expected b'GGUF')."
                    )

                if (
                    os.path.lexists(str(part_path))
                    and ingest._is_symlink_or_reparse(str(part_path))
                ) or (
                    os.path.lexists(str(final_path))
                    and ingest._is_symlink_or_reparse(str(final_path))
                ):
                    raise ValueError(
                        f"Symlink or reparse point rejected at download destination for {f['filename']}."
                    )

                f["sha256_verified"] = bool(expected_sha)
                os.replace(part_path, final_path)
                f["status"] = "completed"
                f["size_bytes"] = final_path.stat().st_size
                f["downloaded_bytes"] = f["size_bytes"]
                self._recalc_job_progress(job)
                self._save_queue()
                self._emit_event(
                    "file_verified",
                    job,
                    {"filename": f["filename"], "sha256": actual_sha},
                )

            with self._lock:
                job["status"] = "completed"
                job["speed_bps"] = 0
                job["progress_pct"] = 100.0
                job["updated_at"] = time.time()
            self._save_queue()

            # Register target directory and index newly downloaded GGUF files
            if self._indexer is not None:
                try:
                    self._indexer.add_watch_folder(
                        job["target_dir"], label="HUGUR Downloads", scan_now=True
                    )
                except Exception as exc:
                    _log.debug("Ignoring download subscriber/index error: %s", exc)

            self._emit_event("completed", job)

        except Exception as exc:
            should_report_error = False
            with self._lock:
                if (
                    (ctrl is None or not ctrl["cancel"].is_set())
                    and job is not None
                    and job.get("status") != "cancelled"
                ):
                    job["status"] = "error"
                    job["error"] = str(exc)
                    job["speed_bps"] = 0
                    job["updated_at"] = time.time()
                    should_report_error = True
            if should_report_error and job is not None:
                self._save_queue()
                self._emit_event("error", job, {"error": str(exc)})
        finally:
            current = threading.current_thread()
            with self._lock:
                if self._threads.get(job_id) is current:
                    self._threads.pop(job_id, None)
                if job_id in self._restart_requested:
                    self._restart_requested.discard(job_id)
                    cur_job = self._jobs.get(job_id)
                    if cur_job is not None and cur_job.get("status") not in (
                        "completed",
                        "paused",
                        "cancelled",
                        "error",
                    ):
                        self._start_worker(job_id)
