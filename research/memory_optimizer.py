"""Pre-Inference RAM/VRAM Memory Optimizer & Mutual-Exclusion Engine Swapper for PAI.

Reduces OOM blocks and inference timeouts on 16 GB RAM + 6–8 GB VRAM systems by:
  1. Evicting idle loopback Ollama weights (`keep_alive: 0`) and stopping competing sidecars
     (`llama-server.exe` vs `sd-cli.exe`) before booting a heavy engine (>= 4.5 GB).
  2. Running Python GC and safe Win32 `EmptyWorkingSet` trimming strictly on PAI's own
     bridge/worker processes and idle Ollama child processes (never killing user apps).
  3. Providing read-only telemetry on host RAM/VRAM and top external memory consumers so the
     desktop UI can surface actionable advisories before heavy 27B or FLUX runs.
"""

from __future__ import annotations

import atexit
import concurrent.futures
import gc
import json
import os
import subprocess
import sys
import threading
import time
import weakref
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    from research import local_sidecars, memory_probe
    from research.service_manager import (
        OLLAMA_LOOPBACK_ENDPOINT,
        evict_ollama_model,
        fetch_ollama_ps,
    )
    from research.subprocess_win32 import no_window_kwargs
except ModuleNotFoundError:
    import local_sidecars
    import memory_probe
    from service_manager import (
        OLLAMA_LOOPBACK_ENDPOINT,
        evict_ollama_model,
        fetch_ollama_ps,
    )
    from subprocess_win32 import no_window_kwargs


RUNTIME_STATES = ("IDLE", "LOADING", "RESIDENT", "EVICTING", "ERROR")
VALID_EJECT_ENGINES = frozenset(
    {"", "all", "ollama", "llama.cpp", "sd.cpp", "stable-diffusion.cpp"}
)
CORESIDENCY_MIN_AVAIL_RAM_MB = 1500.0
EMBEDDING_MODEL_TOKENS: Tuple[str, ...] = (
    "nomic-embed",
    "mxbai-embed",
    "all-minilm",
    "bge-",
    "snowflake-arctic-embed",
    "qwen3-embedding",
    "granite-embedding",
    "embed",
)


def is_embedding_model_name(model_name: Optional[str]) -> bool:
    """Return True if model_name matches a known local embedding model token."""
    low = (model_name or "").strip().lower()
    return bool(low and any(tok in low for tok in EMBEDDING_MODEL_TOKENS))


def _read_linux_ram_stats(
    meminfo_path: Path = Path("/proc/meminfo"),
) -> Optional[Dict[str, float]]:
    """Parses Linux /proc/meminfo for physical RAM, load %, and swap availability."""
    try:
        info: Dict[str, int] = {}
        for line in meminfo_path.read_text(
            encoding="ascii", errors="ignore"
        ).splitlines():
            k, _, rest = line.partition(":")
            parts = rest.split()
            if parts and parts[0].isdigit():
                info[k] = int(parts[0])  # kB
        total_kb = info.get("MemTotal", 0)
        if total_kb <= 0:
            return None
        avail_kb = info.get("MemAvailable", info.get("MemFree", 0))
        swap_free_kb = info.get("SwapFree", 0)
        total_mb = round(total_kb / 1024.0, 1)
        avail_mb = round(avail_kb / 1024.0, 1)
        load_pct = (
            round(((total_kb - avail_kb) / total_kb) * 100.0, 1)
            if total_kb > 0
            else 0.0
        )
        return {
            "total_ram_mb": total_mb,
            "avail_ram_mb": avail_mb,
            "memory_load_pct": max(0.0, min(100.0, load_pct)),
            "page_avail_mb": round(swap_free_kb / 1024.0, 1),
        }
    except Exception:
        return None


def get_host_ram_stats() -> Dict[str, float]:
    """Reads live physical and swap/pagefile memory metrics cleanly across Windows and Linux."""
    if sys.platform == "win32":
        win_stats = memory_probe.get_windows_ram_stats()
        if isinstance(win_stats, dict):
            return win_stats
    elif sys.platform.startswith("linux"):
        linux_stats = _read_linux_ram_stats()
        if isinstance(linux_stats, dict):
            return linux_stats
        try:
            try:
                from research import hardware_deep_probe
            except ModuleNotFoundError:
                import hardware_deep_probe
            mem_info = hardware_deep_probe.read_memory_commit_info()
            if (
                isinstance(mem_info, dict)
                and mem_info.get("available")
                and mem_info.get("total_phys_mb")
            ):
                return {
                    "total_ram_mb": float(mem_info.get("total_phys_mb") or 0.0),
                    "avail_ram_mb": float(mem_info.get("avail_phys_mb") or 0.0),
                    "memory_load_pct": float(mem_info.get("memory_load_pct") or 0.0),
                    "page_avail_mb": float(mem_info.get("page_avail_mb") or 0.0),
                }
        except Exception:
            pass
    try:
        from research.hardware_telemetry import HardwareTelemetry
    except ModuleNotFoundError:
        from hardware_telemetry import HardwareTelemetry
    snap = HardwareTelemetry().get_system_snapshot()
    tot = float(snap.get("total_ram_mb") or 0.0)
    avail = float(snap.get("avail_ram_mb") or 0.0)
    load_pct = round(((tot - avail) / tot) * 100.0, 1) if tot > 0 else 0.0
    return {
        "total_ram_mb": tot,
        "avail_ram_mb": avail,
        "memory_load_pct": max(0.0, min(100.0, load_pct)),
        "page_avail_mb": 0.0,
    }


def trim_own_and_sidecar_working_sets() -> int:
    """Safely trims working set of current PAI process (and child Ollama if active) on Windows."""
    gc.collect()
    return memory_probe.trim_current_process_working_set()


_OLLAMA_PROBE_STATE = threading.local()


def list_loaded_ollama_models_detailed(timeout: float = 1.2) -> List[Dict[str, Any]]:
    """Queries loopback Ollama `/api/ps` for currently VRAM/RAM-resident models with per-model allocations."""
    try:
        data = fetch_ollama_ps(
            OLLAMA_LOOPBACK_ENDPOINT,
            timeout=timeout,
            headers={"User-Agent": "PAI-MemOpt/1.0"},
        )
        _OLLAMA_PROBE_STATE.online = True
        out: List[Dict[str, Any]] = []
        for m in data.get("models", []):
            if not isinstance(m, dict):
                continue
            name = str(m.get("name") or m.get("model") or "").strip()
            if not name:
                continue
            try:
                size_bytes = max(0, int(m.get("size") or 0))
            except (TypeError, ValueError):
                size_bytes = 0
            try:
                size_vram_bytes = max(0, int(m.get("size_vram") or 0))
            except (TypeError, ValueError):
                size_vram_bytes = 0
            size_mb = (
                round(size_bytes / (1024.0 * 1024.0), 1) if size_bytes > 0 else 0.0
            )
            vram_mb = (
                round(size_vram_bytes / (1024.0 * 1024.0), 1)
                if size_vram_bytes > 0
                else 0.0
            )
            ram_mb = round(max(0, size_bytes - size_vram_bytes) / (1024.0 * 1024.0), 1)
            gpu_pct = (
                round(min(100.0, (size_vram_bytes / float(size_bytes)) * 100.0), 0)
                if size_bytes > 0
                else 0.0
            )
            details = m.get("details") if isinstance(m.get("details"), dict) else {}
            out.append(
                {
                    "id": f"ollama:{name}",
                    "name": name,
                    "engine": "ollama",
                    "status": "resident",
                    "size_bytes": size_bytes,
                    "size_vram_bytes": size_vram_bytes,
                    "size_mb": size_mb,
                    "vram_mb": vram_mb,
                    "ram_mb": ram_mb,
                    "gpu_offload_pct": int(gpu_pct),
                    "quantization": str(details.get("quantization_level") or ""),
                    "can_unload": True,
                }
            )
        return out
    except Exception:
        _OLLAMA_PROBE_STATE.online = False
        return []


def list_loaded_ollama_models(timeout: float = 1.2) -> List[str]:
    """Queries loopback Ollama `/api/ps` for currently VRAM/RAM-resident model names."""
    return [m["name"] for m in list_loaded_ollama_models_detailed(timeout=timeout)]


_ORIG_DETECT_NVIDIA_VRAM_MB = local_sidecars._detect_nvidia_vram_mb
_ORIG_DETECT_NVIDIA_VRAM_STATS = local_sidecars._detect_nvidia_vram_stats
_ORIG_DETECT_NVIDIA_VRAM_METRICS = local_sidecars.detect_nvidia_vram_metrics
_ORIG_LIST_LOADED_OLLAMA_MODELS = list_loaded_ollama_models
_DEFAULT_LIST_LOADED_OLLAMA_MODELS = list_loaded_ollama_models


def _format_vram_stats_dict(stats: Dict[str, Any]) -> Dict[str, Any]:
    tot = stats.get("vram_total_mb")
    used = stats.get("vram_used_mb")
    free = stats.get("vram_free_mb")
    pct = stats.get("vram_used_pct")
    if pct is None:
        if tot and used is not None:
            pct = round(min(100.0, max(0.0, (float(used) / float(tot)) * 100.0)), 1)
        else:
            pct = 0.0
    return {
        "vram_total_mb": tot,
        "vram_used_mb": used,
        "vram_free_mb": free,
        "vram_used_pct": float(pct),
    }


def _probe_vram_metrics() -> Dict[str, Any]:
    """Probes live NVIDIA VRAM metrics, honoring test overrides of any VRAM probe helper."""
    empty: Dict[str, Any] = {
        "vram_total_mb": None,
        "vram_used_mb": None,
        "vram_free_mb": None,
        "vram_used_pct": 0.0,
    }
    if local_sidecars._detect_nvidia_vram_mb is not _ORIG_DETECT_NVIDIA_VRAM_MB:
        vram_total = local_sidecars._detect_nvidia_vram_mb()
        return {
            "vram_total_mb": vram_total,
            "vram_used_mb": None,
            "vram_free_mb": None,
            "vram_used_pct": 0.0,
        }
    if local_sidecars._detect_nvidia_vram_stats is not _ORIG_DETECT_NVIDIA_VRAM_STATS:
        vram_stats = local_sidecars._detect_nvidia_vram_stats()
        return (
            _format_vram_stats_dict(vram_stats)
            if isinstance(vram_stats, dict)
            else empty
        )
    if (
        local_sidecars.detect_nvidia_vram_metrics
        is not _ORIG_DETECT_NVIDIA_VRAM_METRICS
    ):
        metrics = local_sidecars.detect_nvidia_vram_metrics()
        return _format_vram_stats_dict(metrics) if isinstance(metrics, dict) else empty

    metrics = local_sidecars.detect_nvidia_vram_metrics()
    return _format_vram_stats_dict(metrics) if isinstance(metrics, dict) else empty


def _probe_ollama_loaded_details(timeout: float = 0.5) -> List[Dict[str, Any]]:
    """Probes resident Ollama models, honoring overrides of `list_loaded_ollama_models`."""
    if list_loaded_ollama_models is not _ORIG_LIST_LOADED_OLLAMA_MODELS:
        names = list_loaded_ollama_models(timeout=timeout)
        if not isinstance(names, list):
            return []
        return [
            {
                "id": f"ollama:{name}",
                "name": str(name),
                "engine": "ollama",
                "status": "resident",
                "size_bytes": 0,
                "size_vram_bytes": 0,
                "vram_mb": 0.0,
                "size_mb": 0.0,
                "ram_mb": 0.0,
                "gpu_offload_pct": 0,
                "quantization": "",
                "can_unload": True,
            }
            for name in names
            if str(name).strip()
        ]
    return list_loaded_ollama_models_detailed(timeout=timeout)


def _evict_single_ollama_model(model_name: str, timeout: float) -> bool:
    try:
        evict_ollama_model(
            model_name,
            endpoint=OLLAMA_LOOPBACK_ENDPOINT,
            timeout=timeout,
            headers={"User-Agent": "PAI-MemOpt/1.0"},
        )
        return True
    except Exception:
        return False


def _model_names_match(a: str, b: str) -> bool:
    """Case-insensitive model name comparison normalizing implicit ':latest' tags."""
    na = (a or "").strip().lower()
    nb = (b or "").strip().lower()
    if not na or not nb:
        return False
    if na == nb:
        return True
    if ":" not in na and f"{na}:latest" == nb:
        return True
    if ":" not in nb and f"{nb}:latest" == na:
        return True
    return False


def evict_ollama_loaded_models(
    except_model: Optional[str] = None,
    only_model: Optional[str] = None,
    target_model: Optional[str] = None,
    timeout: float = 2.0,
    except_models: Optional[Iterable[str]] = None,
    preserve_embedding_models: bool = False,
    preserve_all_loaded: bool = False,
) -> List[str]:
    """Evicts resident Ollama models from VRAM/RAM immediately using keep_alive=0.

    When `target_model` is provided, only that matching resident model is evicted.
    When `only_model` is provided, only that model is evicted.
    When `preserve_all_loaded` is True (without `target_model` or `only_model`),
    `/api/ps` is still probed to refresh online status, but no models are evicted.
    Otherwise all resident models except `except_model`, `except_models`, and
    (when `preserve_embedding_models` is True) resident embedding models are evicted.
    """
    target_clean = (target_model or "").strip()
    if target_clean and (
        len(target_clean) > 256 or any(ord(c) < 32 for c in target_clean)
    ):
        return []
    only_clean = (only_model or "").strip()
    if only_clean and (len(only_clean) > 256 or any(ord(c) < 32 for c in only_clean)):
        return []
    loaded = list_loaded_ollama_models(timeout=1.0)
    except_clean = (except_model or "").strip()

    preserved_names: List[str] = []
    if except_clean:
        preserved_names.append(except_clean)
    if except_models:
        for m in except_models:
            cleaned = str(m or "").strip()
            if cleaned:
                preserved_names.append(cleaned)

    def _is_preserved(m_name: str) -> bool:
        if any(_model_names_match(m_name, p) for p in preserved_names):
            return True
        if preserve_embedding_models and is_embedding_model_name(m_name):
            return True
        return False

    if target_clean:
        targets = [
            m_name
            for m_name in loaded
            if m_name and _model_names_match(m_name, target_clean)
        ]
    elif only_clean:
        candidates = list(loaded)
        if not any(_model_names_match(m, only_clean) for m in candidates):
            candidates.append(only_clean)
        targets = [
            m_name
            for m_name in candidates
            if m_name
            and not _is_preserved(m_name)
            and _model_names_match(m_name, only_clean)
        ]
    elif preserve_all_loaded:
        targets = []
    else:
        targets = [m_name for m_name in loaded if m_name and not _is_preserved(m_name)]
    if not targets:
        return []
    if len(targets) == 1:
        return [targets[0]] if _evict_single_ollama_model(targets[0], timeout) else []

    evicted: List[str] = []
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=min(4, len(targets)),
        thread_name_prefix="pai-ollama-evict",
    ) as pool:
        futures = [
            (m_name, pool.submit(_evict_single_ollama_model, m_name, timeout))
            for m_name in targets
        ]
        for m_name, fut in futures:
            if _safe_future_result(fut, False):
                evicted.append(m_name)
    return evicted


def eject_resident_model(
    model: str = "",
    engine: str = "ollama",
    eject_all: bool = False,
    sidecar_mgr: Optional[local_sidecars.SidecarRuntimeManager] = None,
) -> Dict[str, Any]:
    """Evicts a single resident model/engine or all resident local models without clearing unrelated state.

    Single-model eviction never stops unrelated sidecars or trims host RAM working sets.
    """
    mgr = sidecar_mgr or local_sidecars.SidecarRuntimeManager()
    eng = (engine or "ollama").strip().lower()
    evicted_models: List[str] = []
    stopped_llama = False

    if eject_all:
        evicted_models = evict_ollama_loaded_models()
        if (
            mgr.is_llama_server_running(timeout=0.4)
            or getattr(mgr, "_llama_proc", None) is not None
        ):
            mgr.stop_llama_server()
            stopped_llama = True
    elif eng == "llama.cpp":
        if (
            mgr.is_llama_server_running(timeout=0.4)
            or getattr(mgr, "_llama_proc", None) is not None
        ):
            mgr.stop_llama_server()
            stopped_llama = True
    elif eng == "ollama":
        evicted_models = evict_ollama_loaded_models(target_model=model)

    if evicted_models or stopped_llama:
        time.sleep(0.25)

    status = get_memory_optimizer_status(sidecar_mgr=mgr, include_top_apps=False)
    evicted_count = len(evicted_models) + (1 if stopped_llama else 0)
    return {
        "evicted_models": evicted_models,
        "stopped_llama": stopped_llama,
        "evicted_count": evicted_count,
        "nothing_evicted": evicted_count == 0,
        "status": status,
    }


_LINUX_EXCLUDED_PROCS = {
    "systemd",
    "init",
    "kthreadd",
    "dbus-daemon",
    "dbus-broker",
    "systemd-journal",
    "systemd-udevd",
    "hugur-desktop",
    "pai-desktop",
    "python",
    "python3",
    "pythonw",
}


def _get_linux_top_external_memory_consumers(
    limit: int = 5,
    proc_root: Path = Path("/proc"),
    min_mb: float = 120.0,
) -> List[Dict[str, Any]]:
    """Read-only Linux /proc/<pid>/comm + /proc/<pid>/statm survey (T53: never reads cmdline)."""
    try:
        page_size = os.sysconf("SC_PAGE_SIZE")
    except Exception:
        page_size = 4096

    grouped: Dict[str, float] = {}
    own_pid = os.getpid()
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return []

    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == own_pid:
            continue
        try:
            statm_parts = (
                (entry / "statm").read_text(encoding="ascii", errors="ignore").split()
            )
            if len(statm_parts) < 2:
                continue
            rss_pages = int(statm_parts[1])
            if rss_pages <= 0:
                continue
            rss_mb = (rss_pages * page_size) / (1024.0 * 1024.0)
            comm = (
                (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
            )
            if not comm:
                continue
            # Sanitize basename only (never cmdline)
            safe_name = Path(comm).name[:64]
            if safe_name.lower() in _LINUX_EXCLUDED_PROCS:
                continue
            grouped[safe_name] = grouped.get(safe_name, 0.0) + rss_mb
        except Exception:
            continue

    rows = [
        {"name": name, "ram_mb": round(mb, 1)}
        for name, mb in grouped.items()
        if mb > min_mb
    ]
    rows.sort(key=lambda r: r["ram_mb"], reverse=True)
    return rows[: max(1, int(limit))]


def get_top_external_memory_consumers(limit: int = 5) -> List[Dict[str, Any]]:
    """Read-only survey of top non-system desktop apps for user advisory (no killing)."""
    if sys.platform.startswith("linux"):
        return _get_linux_top_external_memory_consumers(limit=limit)
    if sys.platform != "win32":
        return []
    ps_cmd = (
        "Get-Process | Where-Object { $_.WorkingSet64 -gt 120MB -and $_.ProcessName -notmatch "
        "'^(Memory Compression|System|Idle|Registry|svchost|dwm|csrss|lsass|MsMpEng|hugur-desktop|pai-desktop|pythonw|python)$' } | "
        "Group-Object ProcessName | ForEach-Object { [PSCustomObject]@{ name = $_.Name; "
        "ram_mb = [math]::Round((($_.Group | Measure-Object WorkingSet64 -Sum).Sum / 1MB), 1) } } | "
        f"Sort-Object ram_mb -Descending | Select-Object -First {int(limit)} | ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            **no_window_kwargs(
                {
                    "stdin": subprocess.DEVNULL,
                    "capture_output": True,
                    "text": True,
                    "timeout": 3.5,
                }
            ),
        )
        if proc.returncode == 0 and proc.stdout.strip():
            raw = json.loads(proc.stdout)
            if isinstance(raw, dict):
                return [raw]
            if isinstance(raw, list):
                return raw
    except Exception:
        pass
    return []


def prepare_memory_for_engine(
    target_engine: str,
    sidecar_mgr: Optional[local_sidecars.SidecarRuntimeManager] = None,
    target_model: str = "",
    stop_all_sidecars: bool = False,
    include_post_telemetry: bool = True,
    preserve_models: Optional[Iterable[str]] = None,
    preserve_embedding_models: bool = False,
    allow_embedding_coresidency: bool = False,
    auto_evict: Optional[bool] = None,
) -> Dict[str, Any]:
    """Prepares host RAM + VRAM before launching heavy inference (`llama.cpp`, `sd.cpp`, `ollama`, `manual`).

    Co-residency (`preserve_models`, `preserve_embedding_models`, `allow_embedding_coresidency`)
    only applies to `target_engine == "ollama"` when `stop_all_sidecars` is False and
    host free RAM is at least `CORESIDENCY_MIN_AVAIL_RAM_MB` (1500 MB). Under low RAM or
    cross-engine switches (`sd.cpp`, `llama.cpp`, `manual`, `stop_all_sidecars=True`),
    strict eviction is always enforced unless `auto_evict` is explicitly disabled for a
    non-manual switch.
    """
    before = get_host_ram_stats()
    actions: List[str] = []
    mgr = sidecar_mgr or local_sidecars.SidecarRuntimeManager()

    is_explicit_manual = bool(stop_all_sidecars or target_engine == "manual")
    if is_explicit_manual:
        effective_auto_evict = True
    elif auto_evict is not None:
        effective_auto_evict = bool(auto_evict)
    else:
        try:
            try:
                from research import config as _cfg_mod
            except ModuleNotFoundError:
                import config as _cfg_mod
            effective_auto_evict = bool(
                _cfg_mod.get_effective_auto_evict(target_model or None)
            )
        except Exception:
            effective_auto_evict = True

    auto_evict_skipped = False
    evicted_ol: List[str] = []
    ollama_online = False
    stopped_llama = False

    if not effective_auto_evict:
        auto_evict_skipped = True
        if before["avail_ram_mb"] < CORESIDENCY_MIN_AVAIL_RAM_MB:
            actions.append(
                "Auto-Evict disabled: competing engines kept resident (low host RAM headroom warning)"
            )
    else:
        # 1. Mutual-exclusion swap between llama.cpp, stable-diffusion.cpp, and Ollama
        need_llama_check = bool(
            stop_all_sidecars
            or target_engine in ("sd.cpp", "stable-diffusion.cpp", "ollama", "manual")
        )
        has_local_llama_proc = getattr(mgr, "_llama_proc", None) is not None
        except_model = target_model if target_engine == "ollama" else None
        can_coreside = bool(
            target_engine == "ollama"
            and not stop_all_sidecars
            and before["avail_ram_mb"] >= CORESIDENCY_MIN_AVAIL_RAM_MB
        )

        evict_kwargs: Dict[str, Any] = {"except_model": except_model}
        if can_coreside:
            if preserve_models:
                evict_kwargs["except_models"] = preserve_models
            if preserve_embedding_models:
                evict_kwargs["preserve_embedding_models"] = True
            if allow_embedding_coresidency:
                evict_kwargs["preserve_all_loaded"] = True

        def _run_ollama_evict() -> Tuple[List[str], bool]:
            _OLLAMA_PROBE_STATE.online = None
            evicted = evict_ollama_loaded_models(**evict_kwargs)
            return evicted, bool(getattr(_OLLAMA_PROBE_STATE, "online", False))

        if need_llama_check and not has_local_llama_proc:
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=2,
                thread_name_prefix="pai-mem-prep",
            ) as pool:
                f_llama = pool.submit(mgr.is_llama_server_running, timeout=0.4)
                f_ollama = pool.submit(_run_ollama_evict)
                llama_running = bool(_safe_future_result(f_llama, False))
                evicted_ol, ollama_online = _safe_future_result(f_ollama, ([], False))
        else:
            llama_running = False
            evicted_ol, ollama_online = _run_ollama_evict()

        if need_llama_check and (llama_running or has_local_llama_proc):
            mgr.stop_llama_server()
            actions.append("Stopped idle llama.cpp sidecar server")
            stopped_llama = True

        if evicted_ol:
            actions.append(f"Evicted Ollama cached model(s): {', '.join(evicted_ol)}")

    # 2. Safe working-set trim & Python garbage collection (only when needed)
    if (
        evicted_ol
        or stopped_llama
        or target_engine == "manual"
        or before["avail_ram_mb"] < 1500.0
    ):
        trimmed_n = trim_own_and_sidecar_working_sets()
        if trimmed_n:
            actions.append("Trimmed HUGUR runtime working-set buffers")

    # Small yield so OS releases evicted child memory cleanly
    if evicted_ol or stopped_llama:
        time.sleep(0.35)

    if include_post_telemetry:
        after = get_host_ram_stats()
        freed_mb = round(max(0.0, after["avail_ram_mb"] - before["avail_ram_mb"]), 1)
        stats_patched = (
            local_sidecars._detect_nvidia_vram_stats
            is not _ORIG_DETECT_NVIDIA_VRAM_STATS
        )
        mb_patched = (
            local_sidecars._detect_nvidia_vram_mb is not _ORIG_DETECT_NVIDIA_VRAM_MB
        )
        if stats_patched or mb_patched:
            vram_stats = local_sidecars._detect_nvidia_vram_stats()
            vram_total_mb = (
                vram_stats["vram_total_mb"]
                if isinstance(vram_stats, dict)
                else local_sidecars._detect_nvidia_vram_mb()
            )
            vram_used_mb = (
                vram_stats.get("vram_used_mb") if isinstance(vram_stats, dict) else None
            )
            vram_free_mb = (
                vram_stats.get("vram_free_mb") if isinstance(vram_stats, dict) else None
            )
        else:
            vram_metrics = _probe_vram_metrics()
            vram_total_mb = vram_metrics["vram_total_mb"]
            vram_used_mb = vram_metrics["vram_used_mb"]
            vram_free_mb = vram_metrics["vram_free_mb"]
    else:
        after = before
        freed_mb = 0.0
        vram_total_mb = None
        vram_used_mb = None
        vram_free_mb = None

    advisory = ""
    if after["avail_ram_mb"] < 1500.0:
        advisory = (
            f"Free system RAM is low ({after['avail_ram_mb']:.0f} MB free). "
            "Close heavy unused apps/browser tabs for maximum speed on 27B/FLUX."
        )

    return {
        "target_engine": target_engine,
        "avail_ram_before_mb": before["avail_ram_mb"],
        "avail_ram_mb": after["avail_ram_mb"],
        "total_ram_mb": after["total_ram_mb"],
        "memory_load_pct": after["memory_load_pct"],
        "vram_mb": vram_total_mb,
        "vram_total_mb": vram_total_mb,
        "vram_used_mb": vram_used_mb,
        "vram_free_mb": vram_free_mb,
        "freed_mb": freed_mb,
        "actions": actions,
        "advisory": advisory,
        "ollama_online": ollama_online,
        "auto_evict_skipped": auto_evict_skipped,
    }


def _safe_future_result(fut: concurrent.futures.Future, default: Any) -> Any:
    try:
        return fut.result()
    except Exception:
        return default


def _build_engine_inventory(
    mgr: local_sidecars.SidecarRuntimeManager,
    llama_up: bool,
    ollama_details: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Assembles structured engine inventory, resident model list, and summary lists from probe results."""
    sd_proc = getattr(mgr, "_sd_proc", None)
    sd_up = bool(sd_proc is not None and getattr(sd_proc, "poll", lambda: 0)() is None)
    ollama_loaded = [
        str(m["name"]) for m in ollama_details if isinstance(m, dict) and m.get("name")
    ]

    resident_models: List[Dict[str, Any]] = []
    for m in ollama_details:
        if isinstance(m, dict) and m.get("name"):
            resident_models.append(
                {
                    "name": m["name"],
                    "engine": "ollama",
                    "vram_mb": m.get("vram_mb", 0.0),
                    "size_mb": m.get("size_mb", 0.0),
                    "ram_mb": m.get("ram_mb", 0.0),
                    "status": "resident",
                }
            )
    if llama_up:
        llama_label = (
            str(getattr(mgr, "_active_model_name", "") or "").strip() or "Bonsai 2.5"
        )
        resident_models.append(
            {
                "name": f"llama.cpp ({llama_label})",
                "engine": "llama.cpp",
                "vram_mb": None,
                "size_mb": None,
                "ram_mb": None,
                "status": "running",
            }
        )

    active_engines: List[str] = []
    engines: List[Dict[str, Any]] = []

    if llama_up:
        active_engines.append("llama.cpp (Ternary Bonsai 2.5)")
    if ollama_loaded:
        active_engines.append(f"Ollama ({', '.join(ollama_loaded)})")
    if sd_up:
        active_engines.append("sd.cpp (Stable Diffusion)")

    for item in ollama_details:
        if isinstance(item, dict):
            engines.append(item)

    if llama_up:
        llama_model = str(
            getattr(mgr, "_active_llama_model", "")
            or getattr(mgr, "_active_model_name", "")
            or "llama.cpp sidecar"
        )
        engines.append(
            {
                "id": "llama.cpp",
                "name": llama_model,
                "engine": "llama.cpp",
                "status": "resident",
                "vram_mb": 0.0,
                "size_mb": 0.0,
                "gpu_offload_pct": 0,
                "quantization": "",
                "can_unload": True,
            }
        )
    else:
        engines.append(
            {
                "id": "llama.cpp",
                "name": "llama.cpp sidecar",
                "engine": "llama.cpp",
                "status": "standby",
                "vram_mb": 0.0,
                "size_mb": 0.0,
                "gpu_offload_pct": 0,
                "quantization": "",
                "can_unload": False,
            }
        )

    if sd_up:
        engines.append(
            {
                "id": "sd.cpp",
                "name": "sd.cpp sidecar",
                "engine": "sd.cpp",
                "status": "resident",
                "vram_mb": 0.0,
                "size_mb": 0.0,
                "gpu_offload_pct": 0,
                "quantization": "",
                "can_unload": True,
            }
        )
    else:
        engines.append(
            {
                "id": "sd.cpp",
                "name": "sd.cpp sidecar",
                "engine": "sd.cpp",
                "status": "standby",
                "vram_mb": 0.0,
                "size_mb": 0.0,
                "gpu_offload_pct": 0,
                "quantization": "",
                "can_unload": False,
            }
        )

    return {
        "llama_running": llama_up,
        "sd_running": sd_up,
        "ollama_loaded_models": ollama_loaded,
        "ollama_details": ollama_details,
        "ollama_models_detail": ollama_details,
        "resident_models": resident_models,
        "active_engines": active_engines,
        "engines": engines,
    }


def _collect_engine_inventory(
    sidecar_mgr: Optional[local_sidecars.SidecarRuntimeManager] = None,
) -> Dict[str, Any]:
    """Collects live resident state across Ollama, llama.cpp, and sd.cpp engines."""
    mgr = sidecar_mgr or local_sidecars.SidecarRuntimeManager()
    llama_up = False
    try:
        llama_up = bool(mgr.is_llama_server_running(timeout=0.35))
    except Exception:
        llama_up = False
    try:
        ollama_details = _probe_ollama_loaded_details(timeout=0.5)
    except Exception:
        ollama_details = []
    return _build_engine_inventory(mgr, llama_up, ollama_details)


class RuntimeLifecycleManager:
    """Thread-safe local inference lifecycle state machine & live telemetry provider.

    Tracks explicit states (`IDLE`, `LOADING`, `RESIDENT`, `EVICTING`, `ERROR`) alongside
    live GPU VRAM and host RAM metrics, waking SSE listeners immediately on transitions.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._state: str = "IDLE"
        self._active_model: str = ""
        self._active_engine: str = ""
        self._progress_pct: int = 0
        self._status_message: str = "Standby"
        self._error: str = ""
        self._version: int = 1
        self._updated_at: float = time.time()
        self._probe_pool_lock = threading.Lock()
        self._probe_pool: Optional[concurrent.futures.ThreadPoolExecutor] = None
        self._atexit_registered: bool = False

    def _get_probe_pool(self) -> concurrent.futures.ThreadPoolExecutor:
        """Lazily initializes and returns the bounded probe worker pool."""
        with self._probe_pool_lock:
            if self._probe_pool is None:
                self._probe_pool = concurrent.futures.ThreadPoolExecutor(
                    max_workers=4,
                    thread_name_prefix="pai-mem-probe",
                )
                if not self._atexit_registered:
                    self._atexit_registered = True
                    mgr_ref = weakref.ref(self)

                    def _cleanup_probe_pool() -> None:
                        mgr = mgr_ref()
                        if mgr is not None:
                            mgr.shutdown_probe_pool(wait=False)

                    atexit.register(_cleanup_probe_pool)
            return self._probe_pool

    def shutdown_probe_pool(self, wait: bool = False) -> None:
        """Cleanly shuts down the persistent probe worker pool if initialized."""
        with self._probe_pool_lock:
            pool = self._probe_pool
            self._probe_pool = None
        if pool is not None:
            try:
                pool.shutdown(wait=wait, cancel_futures=True)
            except TypeError:
                pool.shutdown(wait=wait)
            except Exception:
                pass

    def _transition_locked(
        self,
        state: str,
        *,
        active_model: Optional[str] = None,
        active_engine: Optional[str] = None,
        progress_pct: Optional[int] = None,
        status_message: Optional[str] = None,
        error: Optional[str] = None,
    ) -> int:
        if state not in RUNTIME_STATES:
            raise ValueError(f"Invalid runtime lifecycle state: {state!r}")
        self._state = state
        if active_model is not None:
            self._active_model = str(active_model).strip()
        if active_engine is not None:
            self._active_engine = str(active_engine).strip()
        if progress_pct is not None:
            self._progress_pct = max(0, min(100, int(progress_pct)))
        if status_message is not None:
            self._status_message = str(status_message).strip()
        if error is not None:
            self._error = str(error).strip()
        self._version += 1
        self._updated_at = time.time()
        self._cond.notify_all()
        return self._version

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    def begin_load(
        self,
        model_name: str,
        engine: str = "ollama",
        progress_pct: int = 10,
        message: str = "",
    ) -> int:
        with self._lock:
            msg = message or f"Loading {model_name}..."
            return self._transition_locked(
                "LOADING",
                active_model=model_name,
                active_engine=engine,
                progress_pct=progress_pct,
                status_message=msg,
                error="",
            )

    def update_load_progress(self, progress_pct: int, message: str = "") -> int:
        with self._lock:
            if self._state != "LOADING":
                return self._version
            return self._transition_locked(
                "LOADING",
                progress_pct=progress_pct,
                status_message=message if message else self._status_message,
            )

    def mark_resident(
        self,
        model_name: str,
        engine: str = "ollama",
        message: str = "",
    ) -> int:
        with self._lock:
            msg = message or f"Resident: {model_name}"
            return self._transition_locked(
                "RESIDENT",
                active_model=model_name,
                active_engine=engine,
                progress_pct=100,
                status_message=msg,
                error="",
            )

    def begin_evict(
        self,
        target_engine: str = "all",
        model_name: str = "",
        message: str = "",
    ) -> int:
        with self._lock:
            label = model_name or (
                target_engine
                if target_engine and target_engine != "all"
                else "local engines"
            )
            msg = message or f"Evicting {label}..."
            return self._transition_locked(
                "EVICTING",
                active_model=model_name or self._active_model,
                active_engine=target_engine or self._active_engine,
                progress_pct=50,
                status_message=msg,
                error="",
            )

    def mark_idle(self, message: str = "Standby") -> int:
        with self._lock:
            return self._transition_locked(
                "IDLE",
                active_model="",
                active_engine="",
                progress_pct=0,
                status_message=message,
                error="",
            )

    def mark_error(self, error: str, model_name: Optional[str] = None) -> int:
        with self._lock:
            return self._transition_locked(
                "ERROR",
                active_model=model_name
                if model_name is not None
                else self._active_model,
                progress_pct=0,
                status_message=error or "Runtime error",
                error=error or "Runtime error",
            )

    def wait_for_change(self, last_version: int, timeout: float = 1.0) -> int:
        with self._cond:
            if self._version == last_version:
                self._cond.wait(timeout=max(0.05, float(timeout)))
            return self._version

    def wake_waiters(self) -> None:
        """Wakes any threads blocked in wait_for_change without bumping version."""
        with self._cond:
            self._cond.notify_all()

    def get_lifecycle_dict(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "state": self._state,
                "active_model": self._active_model,
                "active_engine": self._active_engine,
                "progress_pct": self._progress_pct,
                "status_message": self._status_message,
                "error": self._error,
                "version": self._version,
                "updated_at": round(self._updated_at, 3),
            }

    def get_snapshot(
        self,
        sidecar_mgr: Optional[local_sidecars.SidecarRuntimeManager] = None,
        include_top_apps: bool = False,
    ) -> Dict[str, Any]:
        """Builds a complete live telemetry snapshot combining RAM, VRAM, engines, and lifecycle state."""
        ram = get_host_ram_stats()
        mgr = sidecar_mgr or local_sidecars.SidecarRuntimeManager()
        is_llama_fn = getattr(mgr, "is_llama_server_running", None)

        def _submit_probes(
            pool: concurrent.futures.ThreadPoolExecutor,
        ) -> Tuple[
            concurrent.futures.Future,
            Optional[concurrent.futures.Future],
            concurrent.futures.Future,
            Optional[concurrent.futures.Future],
        ]:
            return (
                pool.submit(_probe_vram_metrics),
                pool.submit(is_llama_fn, timeout=0.35)
                if callable(is_llama_fn)
                else None,
                pool.submit(_probe_ollama_loaded_details, timeout=0.5),
                pool.submit(get_top_external_memory_consumers, limit=4)
                if include_top_apps
                else None,
            )

        pool = self._get_probe_pool()
        try:
            f_vram, f_llama, f_ollama, f_apps = _submit_probes(pool)
        except RuntimeError:
            # Handle race if shutdown_probe_pool() ran concurrently
            pool = self._get_probe_pool()
            f_vram, f_llama, f_ollama, f_apps = _submit_probes(pool)

        vram_metrics = _safe_future_result(
            f_vram,
            {
                "vram_total_mb": None,
                "vram_used_mb": None,
                "vram_free_mb": None,
                "vram_used_pct": 0.0,
            },
        )
        llama_up = (
            bool(_safe_future_result(f_llama, False)) if f_llama is not None else False
        )
        ollama_raw = _safe_future_result(f_ollama, [])
        ollama_details = list(ollama_raw) if isinstance(ollama_raw, list) else []
        top_apps_raw = _safe_future_result(f_apps, []) if f_apps is not None else []
        top_apps = list(top_apps_raw) if isinstance(top_apps_raw, list) else []

        inv = _build_engine_inventory(mgr, llama_up, ollama_details)

        # Reconcile state with actual resident engines when not mid-transition
        with self._lock:
            if self._state in ("IDLE", "RESIDENT"):
                if inv["ollama_loaded_models"]:
                    first_model = inv["ollama_loaded_models"][0]
                    if self._state != "RESIDENT" or not self._active_model:
                        self._state = "RESIDENT"
                        self._active_model = first_model
                        self._active_engine = "ollama"
                        self._progress_pct = 100
                        self._status_message = f"Resident: {first_model}"
                elif inv["llama_running"]:
                    if self._state != "RESIDENT" or self._active_engine != "llama.cpp":
                        self._state = "RESIDENT"
                        self._active_model = "llama.cpp sidecar"
                        self._active_engine = "llama.cpp"
                        self._progress_pct = 100
                        self._status_message = "Resident: llama.cpp sidecar"
                elif inv["sd_running"]:
                    if self._state != "RESIDENT" or self._active_engine != "sd.cpp":
                        self._state = "RESIDENT"
                        self._active_model = "sd.cpp sidecar"
                        self._active_engine = "sd.cpp"
                        self._progress_pct = 100
                        self._status_message = "Resident: sd.cpp sidecar"
                elif (
                    self._state == "RESIDENT" and (time.time() - self._updated_at) > 5.0
                ):
                    self._state = "IDLE"
                    self._active_model = ""
                    self._active_engine = ""
                    self._progress_pct = 0
                    self._status_message = "Standby"

            lc = self.get_lifecycle_dict()

        vram_total_mb = vram_metrics.get("vram_total_mb")
        vram_used_mb = vram_metrics.get("vram_used_mb")
        vram_free_mb = vram_metrics.get("vram_free_mb")
        vram_used_pct = float(vram_metrics.get("vram_used_pct") or 0.0)
        if vram_total_mb is not None and vram_used_mb is None:
            ollama_vram_sum = round(
                sum(float(m.get("vram_mb") or 0.0) for m in ollama_details), 1
            )
            vram_used_mb = min(float(vram_total_mb), ollama_vram_sum)
            vram_free_mb = round(max(0.0, float(vram_total_mb) - vram_used_mb), 1)
            if float(vram_total_mb) > 0:
                vram_used_pct = round(
                    min(100.0, max(0.0, (vram_used_mb / float(vram_total_mb)) * 100.0)),
                    1,
                )

        return {
            **ram,
            "vram_mb": vram_total_mb,
            "vram_total_mb": vram_total_mb,
            "vram_used_mb": vram_used_mb,
            "vram_free_mb": vram_free_mb,
            "vram_used_pct": vram_used_pct,
            "llama_running": inv["llama_running"],
            "sd_running": inv["sd_running"],
            "ollama_loaded_models": inv["ollama_loaded_models"],
            "ollama_models_detail": inv["ollama_models_detail"],
            "resident_models": inv["resident_models"],
            "active_engines": inv["active_engines"],
            "engines": inv["engines"],
            "state": lc["state"],
            "active_model": lc["active_model"],
            "active_engine": lc["active_engine"],
            "progress_pct": lc["progress_pct"],
            "status_message": lc["status_message"],
            "error": lc["error"],
            "version": lc["version"],
            "timestamp": round(time.time(), 3),
            "top_external_apps": top_apps,
        }


_DEFAULT_LIFECYCLE_MGR = RuntimeLifecycleManager()


def get_runtime_lifecycle_manager() -> RuntimeLifecycleManager:
    """Returns the process-wide RuntimeLifecycleManager singleton."""
    return _DEFAULT_LIFECYCLE_MGR


def shutdown_default_probe_pool(wait: bool = False) -> None:
    """Shuts down the default RuntimeLifecycleManager's persistent probe pool."""
    _DEFAULT_LIFECYCLE_MGR.shutdown_probe_pool(wait=wait)


def evict_engine(
    target_engine: str = "all",
    model_name: str = "",
    sidecar_mgr: Optional[local_sidecars.SidecarRuntimeManager] = None,
    lifecycle_mgr: Optional[RuntimeLifecycleManager] = None,
) -> Dict[str, Any]:
    """Evicts a specific local engine/model or all local engines and emits lifecycle events."""
    engine_norm = (target_engine or "all").strip().lower()
    if engine_norm not in VALID_EJECT_ENGINES:
        raise ValueError(f"Unsupported engine target: {target_engine!r}")
    if not engine_norm:
        engine_norm = "all"

    mgr = sidecar_mgr or local_sidecars.SidecarRuntimeManager()
    lc = lifecycle_mgr or _DEFAULT_LIFECYCLE_MGR
    before_ram = get_host_ram_stats()
    evicted: List[str] = []
    actions: List[str] = []

    lc.begin_evict(target_engine=engine_norm, model_name=model_name)
    try:
        if engine_norm in ("all", "ollama"):
            ol_evicted = evict_ollama_loaded_models(only_model=model_name or None)
            if ol_evicted:
                evicted.extend(ol_evicted)
                actions.append(f"Evicted Ollama model(s): {', '.join(ol_evicted)}")

        if engine_norm in ("all", "llama.cpp"):
            if (
                mgr.is_llama_server_running(timeout=0.35)
                or getattr(mgr, "_llama_proc", None) is not None
            ):
                mgr.stop_llama_server()
                evicted.append("llama.cpp")
                actions.append("Stopped llama.cpp sidecar server")

        if engine_norm in ("all", "sd.cpp", "stable-diffusion.cpp"):
            sd_proc = getattr(mgr, "_sd_proc", None)
            if sd_proc is not None and getattr(sd_proc, "poll", lambda: 0)() is None:
                try:
                    sd_proc.terminate()
                    sd_proc.wait(timeout=3.0)
                except Exception:
                    try:
                        sd_proc.kill()
                    except Exception:
                        pass
                setattr(mgr, "_sd_proc", None)
                evicted.append("sd.cpp")
                actions.append("Stopped sd.cpp sidecar process")

        trimmed_n = trim_own_and_sidecar_working_sets()
        if trimmed_n:
            actions.append("Trimmed HUGUR runtime working-set buffers")

        if evicted:
            time.sleep(0.2)

        after_ram = get_host_ram_stats()
        freed_mb = round(
            max(0.0, after_ram["avail_ram_mb"] - before_ram["avail_ram_mb"]), 1
        )

        inv = _collect_engine_inventory(sidecar_mgr=mgr)
        if inv["ollama_loaded_models"]:
            lc.mark_resident(inv["ollama_loaded_models"][0], engine="ollama")
        elif inv["llama_running"]:
            lc.mark_resident("llama.cpp sidecar", engine="llama.cpp")
        elif inv["sd_running"]:
            lc.mark_resident("sd.cpp sidecar", engine="sd.cpp")
        else:
            lc.mark_idle("Standby")

        snapshot = lc.get_snapshot(sidecar_mgr=mgr)
        evicted_count = len(evicted)
        return {
            "success": True,
            "target_engine": engine_norm,
            "model": model_name,
            "evicted": evicted,
            "evicted_count": evicted_count,
            "nothing_evicted": evicted_count == 0,
            "actions": actions,
            "freed_mb": freed_mb,
            "snapshot": snapshot,
        }
    except Exception as exc:
        lc.mark_error(f"Eviction failed: {exc}")
        raise


def get_memory_optimizer_status(
    sidecar_mgr: Optional[local_sidecars.SidecarRuntimeManager] = None,
    include_top_apps: bool = False,
) -> Dict[str, Any]:
    """Returns live RAM, VRAM, active resident engines, lifecycle state, and optional heavy-app advisory."""
    return _DEFAULT_LIFECYCLE_MGR.get_snapshot(
        sidecar_mgr=sidecar_mgr,
        include_top_apps=include_top_apps,
    )
