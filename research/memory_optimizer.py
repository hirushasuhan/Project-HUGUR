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

import concurrent.futures
import gc
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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


def _model_names_match(a: str, b: str) -> bool:
    """Case-insensitive model name comparison normalizing optional ':latest' tag."""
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


def list_loaded_ollama_models_detailed(timeout: float = 1.2) -> List[Dict[str, Any]]:
    """Queries loopback Ollama `/api/ps` for currently VRAM/RAM-resident models with per-model allocations."""
    try:
        data = fetch_ollama_ps(
            OLLAMA_LOOPBACK_ENDPOINT,
            timeout=timeout,
            headers={"User-Agent": "PAI-MemOpt/1.0"},
        )
        _OLLAMA_PROBE_STATE.online = True
        models_out: List[Dict[str, Any]] = []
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
            size_mb = round(size_bytes / (1024.0 * 1024.0), 1)
            vram_mb = round(size_vram_bytes / (1024.0 * 1024.0), 1)
            ram_mb = round(max(0, size_bytes - size_vram_bytes) / (1024.0 * 1024.0), 1)
            models_out.append(
                {
                    "name": name,
                    "engine": "ollama",
                    "size_bytes": size_bytes,
                    "size_vram_bytes": size_vram_bytes,
                    "size_mb": size_mb,
                    "vram_mb": vram_mb,
                    "size_vram_mb": vram_mb,
                    "ram_mb": ram_mb,
                    "expires_at": str(m.get("expires_at") or ""),
                }
            )
        return models_out
    except Exception:
        _OLLAMA_PROBE_STATE.online = False
        return []


def list_loaded_ollama_models(timeout: float = 1.2) -> List[str]:
    """Queries loopback Ollama `/api/ps` for currently VRAM/RAM-resident model names."""
    return [m["name"] for m in list_loaded_ollama_models_detailed(timeout=timeout)]


_DEFAULT_LIST_LOADED_OLLAMA_MODELS = list_loaded_ollama_models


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


def evict_ollama_loaded_models(
    except_model: Optional[str] = None,
    target_model: Optional[str] = None,
    timeout: float = 2.0,
) -> List[str]:
    """Evicts resident Ollama models from VRAM/RAM immediately using keep_alive=0.

    When `target_model` is provided, only that matching resident model is evicted.
    Otherwise all resident models except `except_model` (if any) are evicted.
    """
    target_clean = (target_model or "").strip()
    if target_clean and (
        len(target_clean) > 256 or any(ord(c) < 32 for c in target_clean)
    ):
        return []
    loaded = list_loaded_ollama_models(timeout=1.0)
    except_clean = (except_model or "").strip()
    targets = [
        m_name
        for m_name in loaded
        if m_name
        and (not target_clean or _model_names_match(m_name, target_clean))
        and not (except_clean and _model_names_match(m_name, except_clean))
    ]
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
    return {
        "evicted_models": evicted_models,
        "stopped_llama": stopped_llama,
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
) -> Dict[str, Any]:
    """Prepares host RAM + VRAM before launching heavy inference (`llama.cpp`, `sd.cpp`, `ollama`, `manual`)."""
    before = get_host_ram_stats()
    actions: List[str] = []
    mgr = sidecar_mgr or local_sidecars.SidecarRuntimeManager()

    # 1. Mutual-exclusion swap between llama.cpp, stable-diffusion.cpp, and Ollama
    need_llama_check = bool(
        stop_all_sidecars
        or target_engine in ("sd.cpp", "stable-diffusion.cpp", "ollama", "manual")
    )
    has_local_llama_proc = getattr(mgr, "_llama_proc", None) is not None
    except_model = target_model if target_engine == "ollama" else None

    def _run_ollama_evict() -> Tuple[List[str], bool]:
        _OLLAMA_PROBE_STATE.online = None
        evicted = evict_ollama_loaded_models(except_model=except_model)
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

    stopped_llama = False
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
    }


def _safe_future_result(fut: concurrent.futures.Future, default: Any) -> Any:
    try:
        return fut.result()
    except Exception:
        return default


def get_memory_optimizer_status(
    sidecar_mgr: Optional[local_sidecars.SidecarRuntimeManager] = None,
    include_top_apps: bool = False,
) -> Dict[str, Any]:
    """Returns live RAM, VRAM (NVML/nvidia-smi or Ollama /api/ps fallback), resident model allocations, and optional heavy-app advisory."""
    ram = get_host_ram_stats()
    mgr = sidecar_mgr or local_sidecars.SidecarRuntimeManager()

    def _probe_vram_snapshot() -> Tuple[Optional[Dict[str, Any]], Optional[int]]:
        stats = local_sidecars._detect_nvidia_vram_stats()
        if isinstance(stats, dict) and stats.get("vram_total_mb"):
            return stats, int(stats["vram_total_mb"])
        return None, local_sidecars._detect_nvidia_vram_mb()

    def _probe_ollama() -> List[Dict[str, Any]]:
        if list_loaded_ollama_models is _DEFAULT_LIST_LOADED_OLLAMA_MODELS:
            raw_details = list_loaded_ollama_models_detailed(timeout=0.5)
            return list(raw_details) if isinstance(raw_details, list) else []
        names = list_loaded_ollama_models(timeout=0.5)
        if not isinstance(names, list):
            return []
        return [
            {
                "name": str(n).strip(),
                "engine": "ollama",
                "size_bytes": 0,
                "size_vram_bytes": 0,
                "size_mb": 0.0,
                "vram_mb": 0.0,
                "size_vram_mb": 0.0,
                "ram_mb": 0.0,
                "expires_at": "",
            }
            for n in names
            if str(n).strip()
        ]

    max_workers = 4 if include_top_apps else 3
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=max_workers,
        thread_name_prefix="pai-mem-probe",
    ) as pool:
        f_vram = pool.submit(_probe_vram_snapshot)
        f_llama = pool.submit(mgr.is_llama_server_running, timeout=0.35)
        f_ollama = pool.submit(_probe_ollama)
        f_apps = (
            pool.submit(get_top_external_memory_consumers, limit=4)
            if include_top_apps
            else None
        )
        vram_stats, fallback_total = _safe_future_result(f_vram, (None, None))
        llama_up = bool(_safe_future_result(f_llama, False))
        ollama_raw = _safe_future_result(f_ollama, [])
        ollama_details = list(ollama_raw) if isinstance(ollama_raw, list) else []
        top_apps_raw = _safe_future_result(f_apps, []) if f_apps is not None else []
        top_apps = list(top_apps_raw) if isinstance(top_apps_raw, list) else []

    ollama_loaded = [
        m["name"] for m in ollama_details if isinstance(m, dict) and m.get("name")
    ]

    def _entry_vram_mb(entry: Dict[str, Any]) -> float:
        raw_v = entry.get("vram_mb")
        if raw_v is None:
            raw_v = entry.get("size_vram_mb")
        return float(raw_v or 0.0)

    ollama_vram_used_mb = round(
        sum(_entry_vram_mb(m) for m in ollama_details if isinstance(m, dict)),
        1,
    )

    vram_total_mb: Optional[int] = None
    vram_used_mb: Optional[float] = None
    vram_free_mb: Optional[float] = None
    vram_source = "none"

    if isinstance(vram_stats, dict) and vram_stats.get("vram_total_mb"):
        vram_total_mb = int(vram_stats["vram_total_mb"])
        if vram_stats.get("vram_used_mb") is not None:
            vram_used_mb = int(vram_stats["vram_used_mb"])
            vram_free_mb = (
                int(vram_stats["vram_free_mb"])
                if vram_stats.get("vram_free_mb") is not None
                else max(0, vram_total_mb - vram_used_mb)
            )
            vram_source = "nvidia-smi"
        elif ollama_vram_used_mb > 0:
            vram_used_mb = min(float(vram_total_mb), ollama_vram_used_mb)
            vram_free_mb = round(max(0.0, float(vram_total_mb) - vram_used_mb), 1)
            vram_source = "ollama_ps"
        else:
            vram_used_mb = 0.0
            vram_free_mb = float(vram_total_mb)
            vram_source = "nvidia-smi"
    else:
        if fallback_total:
            vram_total_mb = int(fallback_total)
        if ollama_vram_used_mb > 0:
            vram_used_mb = (
                min(float(vram_total_mb), ollama_vram_used_mb)
                if vram_total_mb is not None
                else ollama_vram_used_mb
            )
            vram_source = "ollama_ps"
            if vram_total_mb is not None:
                vram_free_mb = round(max(0.0, float(vram_total_mb) - vram_used_mb), 1)
        elif vram_total_mb is not None:
            vram_used_mb = 0
            vram_free_mb = vram_total_mb
            vram_source = "nvidia-smi"
        else:
            vram_used_mb = 0.0
            vram_free_mb = None

    resident_models: List[Dict[str, Any]] = []
    for m in ollama_details:
        if not isinstance(m, dict) or not m.get("name"):
            continue
        m_vram = _entry_vram_mb(m)
        m_size = float(m.get("size_mb") or 0.0)
        m_ram = (
            float(m["ram_mb"])
            if m.get("ram_mb") is not None
            else round(max(0.0, m_size - m_vram), 1)
        )
        resident_models.append(
            {
                "name": m["name"],
                "engine": "ollama",
                "vram_mb": m_vram,
                "size_mb": m_size,
                "ram_mb": m_ram,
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

    active_engines = []
    if llama_up:
        active_engines.append("llama.cpp (Ternary Bonsai 2.5)")
    if ollama_loaded:
        active_engines.append(f"Ollama ({', '.join(ollama_loaded)})")

    res = {
        **ram,
        "vram_mb": vram_total_mb,
        "vram_total_mb": vram_total_mb,
        "vram_used_mb": vram_used_mb,
        "vram_free_mb": vram_free_mb,
        "vram_source": vram_source,
        "llama_running": llama_up,
        "ollama_loaded_models": ollama_loaded,
        "ollama_loaded_details": ollama_details,
        "ollama_models_detail": ollama_details,
        "resident_models": resident_models,
        "active_engines": active_engines,
        "top_external_apps": top_apps,
    }
    return res
