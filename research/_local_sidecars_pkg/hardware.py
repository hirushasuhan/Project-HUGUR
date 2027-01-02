"""Internal hardware submodule for research.local_sidecars."""

from __future__ import annotations

import logging
import math
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from research import (
    hardware_deep_probe,
    hardware_telemetry,
    ingest,
    model_resource_manager,
    net_guard,  # noqa: F401
)
from research._local_sidecars_pkg.catalog import (
    _estimate_model_layers,
    _estimate_model_size_gb,
    find_llama_server_binary,
    find_sd_cpp_binary,
    get_disk_free_gb,
    get_model_spec,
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


def check_runtime_admission(
    model_name: str,
    size_gb: float = 0.0,
    streaming_image: bool = False,
    gguf_path: Path | None = None,
    profile: str | None = None,
    load_overrides: dict[str, Any] | None = None,
    draft_model_name: str | None = None,
    draft_size_gb: float | None = None,
    draft_gguf_path: Path | None = None,
) -> dict[str, Any]:
    """Gate 3: Live pre-load RAM/VRAM admission check using Overmind KV-cache & Commit physics."""
    est_gb = _estimate_model_size_gb(
        model_name, size_gb, streaming_image=streaming_image
    )

    resolved_profile = profile
    resolved_overrides = load_overrides
    try:
        from research import config as _cfg_mod

        if not resolved_profile:
            resolved_profile = _cfg_mod.get_saved_hw_resource_profile()
        if resolved_overrides is None:
            resolved_overrides = _cfg_mod.get_model_load_config(model_name)
            if not resolved_overrides and gguf_path is not None:
                resolved_overrides = _cfg_mod.get_model_load_config(
                    Path(gguf_path).name
                )
    except Exception:
        if not resolved_profile:
            resolved_profile = "auto_balanced"
        if resolved_overrides is None:
            resolved_overrides = {}
    resolved_profile = str(resolved_profile or "auto_balanced")
    if not isinstance(resolved_overrides, dict):
        resolved_overrides = {}

    if gguf_path is not None:
        meta = model_resource_manager.inspect_gguf_metadata(gguf_path)
        if not meta.get("valid"):
            err = meta.get("error") or "Invalid GGUF header"
            snap = hardware_telemetry.HardwareTelemetry(
                cpu_sample_ms=0
            ).get_system_snapshot()
            tier = snap["budget"].compute_tier
            raw_avail = snap.get("avail_ram_mb")
            avail_ram_fallback = (
                round(max(0.0, float(raw_avail)), 1) if raw_avail is not None else 0.0
            )
            return {
                "allowed": False,
                "tier": tier,
                "fit_mode": "INVALID_GGUF",
                "recommended_gpu_layers": 0,
                "recommended_ctx_size": 0,
                "kv_on_gpu": False,
                "avail_ram_mb": avail_ram_fallback,
                "vram_mb": _detect_nvidia_vram_mb(),
                "reason": f"Admission blocked (T52 invalid GGUF): {err}",
            }

    if os.environ.get("HUGUR_KV_PHYSICS_ADMISSION", "1") != "0":
        try:
            deep_snap = hardware_deep_probe.get_deep_hardware_snapshot(cpu_sample_ms=0)
            budget_info = (
                deep_snap.get("budget") if isinstance(deep_snap, dict) else None
            )
            if isinstance(budget_info, dict):
                tier = str(budget_info.get("compute_tier") or "BALANCED")
            elif budget_info is not None and hasattr(budget_info, "compute_tier"):
                tier = str(budget_info.compute_tier)
            else:
                tier = "BALANCED"
            solved = model_resource_manager.solve_optimal_runtime_profile(
                model_name=model_name,
                weight_gb=est_gb,
                hw_snapshot=deep_snap,
                gguf_path=gguf_path,
                profile=resolved_profile,
                overrides=resolved_overrides or None,
                draft_model_name=draft_model_name,
                draft_weight_gb=draft_size_gb,
                draft_gguf_path=draft_gguf_path,
            )
            vram_free_mb = solved.get("vram_free_mb")
            vram_mb = (
                vram_free_mb if vram_free_mb is not None else _detect_nvidia_vram_mb()
            )
            return {
                "allowed": bool(solved["allowed"]),
                "tier": tier,
                "profile": solved.get("profile", resolved_profile),
                "has_custom_override": bool(solved.get("has_custom_override", False)),
                "fit_mode": solved["fit_mode"],
                "recommended_gpu_layers": int(solved["n_gpu_layers"]),
                "recommended_ctx_size": int(solved["recommended_ctx_size"]),
                "kv_dtype": solved["kv_dtype"],
                "kv_cache_k": solved.get("kv_cache_k", solved["kv_dtype"]),
                "kv_cache_v": solved.get("kv_cache_v", solved["kv_dtype"]),
                "flash_attention": bool(solved.get("flash_attention", True)),
                "kv_cache_gb": solved["kv_cache_gb"],
                "kv_on_gpu": bool(solved["kv_on_gpu"]),
                "draft_model": solved.get("draft_model"),
                "draft_vram_est_gb": solved.get("draft_vram_est_gb", 0.0),
                "draft_max_tokens": int(
                    solved.get(
                        "draft_max_tokens",
                        model_resource_manager.DEFAULT_DRAFT_MAX_TOKENS,
                    )
                ),
                "draft_p_min": float(
                    solved.get(
                        "draft_p_min",
                        model_resource_manager.DEFAULT_DRAFT_P_MIN,
                    )
                ),
                "cache_ram_mb": solved["cache_ram_mb"],
                "fit_target_mb": solved["fit_target_mb"],
                "n_threads": solved["n_threads"],
                "vram_spillover_risk": solved.get(
                    "vram_spillover_risk", solved.get("wddm_spillover_risk", False)
                ),
                "wddm_spillover_risk": solved.get(
                    "wddm_spillover_risk", solved.get("vram_spillover_risk", False)
                ),
                "avail_ram_mb": solved["effective_ram_mb"],
                "vram_mb": vram_mb,
                "reason": solved["advisory"],
            }
        except Exception as exc:
            _log.warning(
                "KV-physics runtime admission failed for '%s'; failing closed: %s",
                model_name,
                exc,
                exc_info=True,
            )
            fallback_tier = "BALANCED"
            avail_ram_fallback = 0.0
            try:
                snap = hardware_telemetry.HardwareTelemetry(
                    cpu_sample_ms=0
                ).get_system_snapshot()
                budget_fb = snap.get("budget") if isinstance(snap, dict) else None
                if isinstance(budget_fb, dict):
                    fallback_tier = str(budget_fb.get("compute_tier") or "BALANCED")
                elif budget_fb is not None and hasattr(budget_fb, "compute_tier"):
                    fallback_tier = str(budget_fb.compute_tier)
                raw_avail = snap.get("avail_ram_mb") if isinstance(snap, dict) else None
                if raw_avail is not None:
                    avail_ram_fallback = round(max(0.0, float(raw_avail)), 1)
            except Exception as snap_exc:
                _log.debug(
                    "Fallback HardwareTelemetry snapshot failed during fail-closed admission: %s",
                    snap_exc,
                )
            return {
                "allowed": False,
                "tier": fallback_tier,
                "fit_mode": "LOW_HEADROOM_WARN",
                "recommended_gpu_layers": 0,
                "recommended_ctx_size": 2048,
                "kv_on_gpu": False,
                "avail_ram_mb": avail_ram_fallback,
                "vram_mb": _detect_nvidia_vram_mb(),
                "reason": (
                    f"Admission blocked (fail-closed): hardware probe/solver error for '{model_name}': {exc}"
                ),
            }

    snap = hardware_telemetry.HardwareTelemetry(cpu_sample_ms=0).get_system_snapshot()
    tier = snap["budget"].compute_tier
    hw_fit = assess_model_hardware_fit(model_name, est_gb)
    raw_avail_ram = snap.get("avail_ram_mb")
    avail_ram = (
        float(raw_avail_ram)
        if raw_avail_ram is not None
        else float(hw_fit.avail_ram_mb)
    )

    if avail_ram >= 9500.0:
        safe_ctx = 16384
    elif avail_ram >= 5500.0:
        safe_ctx = 8192
    elif avail_ram >= 2500.0:
        safe_ctx = 4096
    else:
        safe_ctx = 3072

    combined_mb = avail_ram + float(hw_fit.vram_mb or 0)
    allowed = True
    reason = hw_fit.advisory
    if avail_ram < 1024.0 or (
        est_gb >= 5.0 and avail_ram < 1500.0 and combined_mb < (est_gb * 1024.0 * 0.8)
    ):
        allowed = False
        reason = (
            f"Admission blocked to prevent OOM freeze: '{model_name}' (~{est_gb:.1f} GB effective peak) needs more free memory "
            f"(only {avail_ram:.0f} MB free RAM, {hw_fit.vram_mb or 0} MB VRAM)."
        )

    return {
        "allowed": allowed,
        "tier": tier,
        "fit_mode": hw_fit.fit_mode,
        "recommended_gpu_layers": hw_fit.recommended_gpu_layers,
        "recommended_ctx_size": safe_ctx,
        "kv_on_gpu": bool(
            hw_fit.recommended_gpu_layers > 0 and (hw_fit.vram_mb or 0) > 0
        ),
        "avail_ram_mb": round(avail_ram, 1),
        "vram_mb": hw_fit.vram_mb,
        "reason": reason,
    }


_ORIG_QUERY_GPUS_VIA_NVML = hardware_deep_probe._query_gpus_via_nvml

_VRAM_PROBE_CACHE_LOCK = threading.Lock()

_VRAM_PROBE_POSITIVE_TTL_SEC = float(
    getattr(hardware_deep_probe, "_SMI_CACHE_TTL_SEC", 1.5)
)

_VRAM_PROBE_NEGATIVE_TTL_SEC = 5.0

_VRAM_PROBE_CACHE_ENTRY: (
    tuple[tuple[Any, ...], float, bool, dict[str, int | None] | None] | None
) = None

_VRAM_PROBE_INFLIGHT: dict[
    tuple[Any, ...],
    tuple[threading.Event, list[dict[str, int | None] | None]],
] = {}


def reset_nvidia_vram_probe_cache() -> None:
    """Clears the shared NVIDIA VRAM probe cache (intended for unit test isolation)."""
    global _VRAM_PROBE_CACHE_ENTRY
    with _VRAM_PROBE_CACHE_LOCK:
        _VRAM_PROBE_CACHE_ENTRY = None


def _vram_probe_cache_key() -> tuple[Any, ...]:
    """Returns a key identifying the active platform and probe callables.

    Constant in production so all callers share one cache slot; automatically
    isolates unit tests that monkeypatch NVML, path resolution, or subprocess.run.
    """
    return (
        sys.platform,
        id(hardware_deep_probe._query_gpus_via_nvml),
        id(getattr(hardware_deep_probe, "_query_gpu_vram_via_nvml", None)),
        id(getattr(hardware_deep_probe, "probe_nvidia_vram_metrics", None)),
        id(hardware_deep_probe._query_gpus_via_nvidia_smi),
        id(_find_nvidia_smi_binary),
        id(hardware_deep_probe._resolve_trusted_linux_path),
        id(hardware_deep_probe.subprocess.run),
        id(subprocess.run),
    )


def _extract_max_nvidia_vram_stats(
    probe_res: dict[str, Any] | None,
) -> dict[str, int | None] | None:
    """Extracts live used/free/total VRAM (MB) for the largest NVIDIA GPU from hardware_deep_probe output."""
    metrics = hardware_deep_probe._extract_max_nvidia_vram_metrics(probe_res)
    if metrics is None:
        return None
    return {
        "vram_used_mb": metrics["vram_used_mb"],
        "vram_free_mb": metrics["vram_free_mb"],
        "vram_total_mb": metrics["vram_total_mb"],
    }


def _find_nvidia_smi_binary() -> Path | None:
    """Locates nvidia-smi strictly via pinned OS paths (never PATH lookup)."""
    if sys.platform == "win32":
        smi_candidates = [
            Path(os.environ.get("SystemRoot", r"C:\Windows"))
            / "System32"
            / "nvidia-smi.exe",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
            / "NVIDIA Corporation"
            / "NVSMI"
            / "nvidia-smi.exe",
        ]
        for p in smi_candidates:
            try:
                if p.is_file() and not ingest._is_symlink_or_reparse(str(p)):
                    return p
            except Exception as exc:
                _log.debug("Skipping nvidia-smi candidate: %s", exc)
                continue
        return None
    if sys.platform.startswith("linux"):
        for cand in getattr(
            hardware_deep_probe,
            "_LINUX_NVIDIA_SMI_CANDIDATES",
            ("/usr/bin/nvidia-smi", "/usr/local/nvidia/bin/nvidia-smi"),
        ):
            try:
                resolved = hardware_deep_probe._resolve_trusted_linux_path(
                    cand,
                    trusted_roots=hardware_deep_probe._LINUX_TRUSTED_BIN_ROOTS,
                    require_executable=True,
                )
                if resolved is not None:
                    return resolved
            except Exception as exc:
                _log.debug("Skipping nvidia-smi candidate: %s", exc)
                continue
    return None


def _parse_nvidia_smi_vram_csv(stdout: str) -> dict[str, int | None] | None:
    """Parses nvidia-smi CSV VRAM output and returns stats for the GPU with largest total VRAM."""

    def _parse_float(raw: str) -> float | None:
        s = raw.strip()
        if not s or s.lower() in ("n/a", "[n/a]", "[not supported]", "unknown"):
            return None
        try:
            val = float(s)
            return val if (math.isfinite(val) and val >= 0) else None
        except ValueError:
            return None

    best: dict[str, int | None] | None = None
    for line in stdout.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            continue
        if len(parts) >= 5 and _parse_float(parts[1]) is None:
            # 5+-column format: index, name, memory.total, memory.used, memory.free, ...
            tot_f = _parse_float(parts[2])
            used_f = _parse_float(parts[3])
            free_f = _parse_float(parts[4])
        else:
            p0 = _parse_float(parts[0])
            p1 = _parse_float(parts[1])
            p2 = _parse_float(parts[2])
            # Primary query order is memory.used, memory.free, memory.total.
            # Support legacy 3-column order (memory.total, memory.used, memory.free) when
            # col0 strictly exceeds col2 and is at least col1.
            if (
                p0 is not None
                and p2 is not None
                and p0 > p2
                and (p1 is None or p0 >= p1)
            ):
                tot_f, used_f, free_f = p0, p1, p2
            else:
                used_f, free_f, tot_f = p0, p1, p2

        if tot_f is None or tot_f <= 0:
            continue
        total_mb = int(tot_f)
        used_mb = int(round(used_f)) if used_f is not None else None
        free_mb = int(round(free_f)) if free_f is not None else None
        if used_mb is not None and free_mb is None:
            free_mb = max(0, total_mb - used_mb)
        elif free_mb is not None and used_mb is None:
            used_mb = max(0, total_mb - free_mb)
        cand: dict[str, int | None] = {
            "vram_used_mb": used_mb,
            "vram_free_mb": free_mb,
            "vram_total_mb": total_mb,
        }
        if best is None or int(cand["vram_total_mb"] or 0) > int(
            best["vram_total_mb"] or 0
        ):
            best = cand
    return best


_ORIG_FIND_NVIDIA_SMI_BINARY = _find_nvidia_smi_binary

_ORIG_SUBPROCESS_RUN = subprocess.run


def _probe_nvidia_vram_uncached() -> dict[str, int | None] | None:
    """Executes one NVML-first (memory-only) or pinned nvidia-smi VRAM probe (never shell=True)."""
    if sys.platform != "win32" and not sys.platform.startswith("linux"):
        return None

    # Delegate to hardware_deep_probe.probe_nvidia_vram_metrics() in production
    # (retaining Windows ProgramW6432 fallback, symlink/reparse guards, Linux
    # _LINUX_TRUSTED_BIN_ROOTS, stdin=DEVNULL, shell=False, and _SMI_CACHE)
    # unless a test explicitly monkeypatched local_sidecars's nvidia-smi hooks.
    if (
        _find_nvidia_smi_binary is _ORIG_FIND_NVIDIA_SMI_BINARY
        and subprocess.run is _ORIG_SUBPROCESS_RUN
    ):
        metrics = hardware_deep_probe.probe_nvidia_vram_metrics()
        if not isinstance(metrics, dict) or metrics.get("vram_total_mb") is None:
            return None
        return {
            "vram_used_mb": metrics.get("vram_used_mb"),
            "vram_free_mb": metrics.get("vram_free_mb"),
            "vram_total_mb": metrics.get("vram_total_mb"),
        }

    nvml_res: dict[str, Any] | None = None
    try:
        if hardware_deep_probe._query_gpus_via_nvml is not _ORIG_QUERY_GPUS_VIA_NVML:
            nvml_res = hardware_deep_probe._query_gpus_via_nvml()
        else:
            vram_nvml = getattr(
                hardware_deep_probe,
                "_query_gpu_vram_via_nvml",
                hardware_deep_probe._query_gpus_via_nvml,
            )
            nvml_res = vram_nvml()
    except Exception as exc:
        _log.debug("NVML VRAM probe failed: %s", exc)
        nvml_res = None

    nvml_stats = _extract_max_nvidia_vram_stats(nvml_res)
    if nvml_stats is not None:
        return nvml_stats

    smi = _find_nvidia_smi_binary()
    if smi is None:
        return None

    try:
        proc = subprocess.run(
            [
                str(smi),
                "--query-gpu=memory.used,memory.free,memory.total",
                "--format=csv,noheader,nounits",
            ],
            **no_window_kwargs(
                {
                    "shell": False,
                    "stdin": subprocess.DEVNULL,
                    "capture_output": True,
                    "text": True,
                    "timeout": 2.0,
                    "creationflags": 0,
                }
            ),
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return _parse_nvidia_smi_vram_csv(proc.stdout)
    except Exception as exc:
        _log.debug("nvidia-smi VRAM probe failed: %s", exc)
    return None


def _probe_nvidia_vram_cached() -> dict[str, int | None] | None:
    """Thread-safe, single-flight cached NVIDIA VRAM probe with positive TTL and negative backoff."""
    global _VRAM_PROBE_CACHE_ENTRY
    if sys.platform != "win32" and not sys.platform.startswith("linux"):
        return None

    key = _vram_probe_cache_key()
    with _VRAM_PROBE_CACHE_LOCK:
        now = time.monotonic()
        if _VRAM_PROBE_CACHE_ENTRY is not None:
            cached_key, cached_ts, is_positive, cached_val = _VRAM_PROBE_CACHE_ENTRY
            ttl = (
                _VRAM_PROBE_POSITIVE_TTL_SEC
                if is_positive
                else _VRAM_PROBE_NEGATIVE_TTL_SEC
            )
            elapsed = now - cached_ts
            if cached_key == key and 0.0 <= elapsed < ttl:
                return dict(cached_val) if cached_val is not None else None

        inflight = _VRAM_PROBE_INFLIGHT.get(key)
        if inflight is not None:
            inflight_ev, result_box = inflight
            is_leader = False
        else:
            inflight_ev = threading.Event()
            result_box = []
            _VRAM_PROBE_INFLIGHT[key] = (inflight_ev, result_box)
            is_leader = True

    if not is_leader:
        inflight_ev.wait(timeout=3.0)
        if result_box:
            res = result_box[0]
            return dict(res) if res is not None else None
        return None

    result: dict[str, int | None] | None = None
    try:
        result = _probe_nvidia_vram_uncached()
    finally:
        done_ts = time.monotonic()
        cached_copy = dict(result) if result is not None else None
        with _VRAM_PROBE_CACHE_LOCK:
            _VRAM_PROBE_CACHE_ENTRY = (
                key,
                done_ts,
                result is not None,
                cached_copy,
            )
            result_box.append(cached_copy)
            if _VRAM_PROBE_INFLIGHT.get(key) == (inflight_ev, result_box):
                _VRAM_PROBE_INFLIGHT.pop(key, None)
            inflight_ev.set()

    return dict(result) if result is not None else None


def detect_nvidia_vram_metrics() -> dict[str, Any]:
    """Returns cached live NVIDIA total, used, free VRAM (MB) and usage percentage."""
    stats = _probe_nvidia_vram_cached()
    if stats is None or stats.get("vram_total_mb") is None:
        return {
            "vram_total_mb": None,
            "vram_used_mb": None,
            "vram_free_mb": None,
            "vram_used_pct": 0.0,
        }
    raw_tot = stats.get("vram_total_mb")
    tot = int(raw_tot) if raw_tot is not None else 0
    used = stats.get("vram_used_mb")
    free = stats.get("vram_free_mb")
    pct = (
        round(min(100.0, max(0.0, (used / float(tot)) * 100.0)), 1)
        if used is not None and tot > 0
        else 0.0
    )
    return {
        "vram_total_mb": tot,
        "vram_used_mb": used,
        "vram_free_mb": free,
        "vram_used_pct": pct,
    }


def _detect_nvidia_vram_stats() -> dict[str, int | None] | None:
    """Returns cached live used, free, and total NVIDIA VRAM in MB (or None)."""
    return _probe_nvidia_vram_cached()


def _detect_nvidia_vram_mb() -> int | None:
    """Returns cached max NVIDIA total VRAM (MB) without recursive fallback."""
    stats = _probe_nvidia_vram_cached()
    if stats is not None:
        raw_tot = stats.get("vram_total_mb")
        if raw_tot is not None:
            return int(raw_tot)
    return None


@dataclass
class HardwareFitAssessment:
    model_name: str
    size_gb: float
    avail_ram_mb: float
    vram_mb: int | None
    fit_mode: (
        str  # GPU_FULL | HYBRID_GPU_RAM_OFFLOAD | CPU_RAM_ONLY | LOW_HEADROOM_WARN
    )
    recommended_gpu_layers: int
    advisory: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_UNSET: Any = object()


def probe_hardware_fit_inputs() -> tuple[float, int | None]:
    """Probes host available RAM (MB) and NVIDIA VRAM (MB) once without CPU sleep."""
    snap = hardware_telemetry.HardwareTelemetry(cpu_sample_ms=0).get_system_snapshot()
    avail_ram_mb = float(snap.get("avail_ram_mb") or 0.0)
    vram_mb = _detect_nvidia_vram_mb()
    return avail_ram_mb, vram_mb


def assess_model_hardware_fit(
    model_name: str,
    size_gb: float,
    *,
    avail_ram_mb: Any = _UNSET,
    vram_mb: Any = _UNSET,
) -> HardwareFitAssessment:
    """Computes VRAM + RAM fit & accurate layer offload using real model block count."""
    if avail_ram_mb is _UNSET and vram_mb is _UNSET:
        avail_ram_mb, vram_mb = probe_hardware_fit_inputs()
    else:
        if avail_ram_mb is _UNSET:
            snap = hardware_telemetry.HardwareTelemetry(
                cpu_sample_ms=0
            ).get_system_snapshot()
            avail_ram_mb = float(snap.get("avail_ram_mb") or 0.0)
        else:
            avail_ram_mb = float(avail_ram_mb or 0.0)
        if vram_mb is _UNSET:
            vram_mb = _detect_nvidia_vram_mb()
    needed_mb = float(size_gb) * 1024.0 + 768.0
    total_layers = _estimate_model_layers(model_name)

    def _calc_offload_layers(vram: int) -> int:
        # Reserve ~1050 MB VRAM for KV cache + Windows DWM so WDDM never spills GPU tensors to slow shared RAM
        usable_mb = max(512.0, float(vram) - 1050.0)
        ratio = max(0.20, min(0.95, usable_mb / max(1.0, float(size_gb) * 1024.0)))
        return min(total_layers, max(8, int(round(total_layers * ratio))))

    if vram_mb and vram_mb >= needed_mb:
        return HardwareFitAssessment(
            model_name=model_name,
            size_gb=size_gb,
            avail_ram_mb=round(avail_ram_mb, 1),
            vram_mb=vram_mb,
            fit_mode="GPU_FULL",
            recommended_gpu_layers=99,
            advisory=f"Fits inside GPU VRAM ({vram_mb} MB available).",
        )
    if vram_mb and (vram_mb + avail_ram_mb) >= needed_mb:
        layers = _calc_offload_layers(vram_mb)
        return HardwareFitAssessment(
            model_name=model_name,
            size_gb=size_gb,
            avail_ram_mb=round(avail_ram_mb, 1),
            vram_mb=vram_mb,
            fit_mode="HYBRID_GPU_RAM_OFFLOAD",
            recommended_gpu_layers=layers,
            advisory=(
                f"GPU VRAM ({vram_mb} MB) < {size_gb:.1f} GB weight; hybrid GPU+RAM offload "
                f"(~{layers}/{total_layers} layers on CUDA + remainder in system RAM)."
            ),
        )
    if avail_ram_mb >= needed_mb:
        return HardwareFitAssessment(
            model_name=model_name,
            size_gb=size_gb,
            avail_ram_mb=round(avail_ram_mb, 1),
            vram_mb=vram_mb,
            fit_mode="CPU_RAM_ONLY",
            recommended_gpu_layers=0,
            advisory=f"Runs in system RAM ({avail_ram_mb:.0f} MB free, CPU inference).",
        )
    offload_layers = (
        _calc_offload_layers(vram_mb) if (vram_mb and vram_mb >= 2048) else 0
    )
    return HardwareFitAssessment(
        model_name=model_name,
        size_gb=size_gb,
        avail_ram_mb=round(avail_ram_mb, 1),
        vram_mb=vram_mb,
        fit_mode="LOW_HEADROOM_WARN",
        recommended_gpu_layers=offload_layers,
        advisory=(
            f"Low headroom warning: {size_gb:.2f} GB model may exceed free RAM/VRAM "
            f"(RAM free={avail_ram_mb:.0f} MB, VRAM={vram_mb or 0} MB; offloading ~{offload_layers}/{total_layers} GPU layers)."
        ),
    )


def resolve_gguf_bundle_for_load(
    model_path: Path,
    mmproj_path: Path | None = None,
    *,
    is_symlink_fn: Callable[[str], bool] | None = None,
) -> tuple[bool, str, int, list[Path]]:
    """Validates a GGUF model (plus sibling shards and optional mmproj) and computes total load bytes.

    Rejects symlinks/reparse points on the target model, every sibling shard, and any active
    ``mmproj`` file, and fails closed if a split GGUF bundle is missing any shard.
    """
    sym_check = is_symlink_fn or ingest._is_symlink_or_reparse
    target_gguf = Path(model_path)

    if (
        not target_gguf.is_file()
        or target_gguf.is_symlink()
        or sym_check(str(target_gguf))
    ):
        return False, "Invalid or symlinked GGUF model path rejected.", 0, []

    mmproj_bytes = 0
    if mmproj_path is not None:
        target_mmproj = Path(mmproj_path)
        if (
            not target_mmproj.is_file()
            or target_mmproj.is_symlink()
            or sym_check(str(target_mmproj))
        ):
            return (
                False,
                "Invalid or symlinked mmproj projector path rejected.",
                0,
                [],
            )
        try:
            mmproj_bytes = target_mmproj.stat().st_size
        except OSError as exc:
            return False, f"Failed to stat mmproj projector file: {exc}", 0, []

    m_shard = GGUF_SHARD_RE.match(target_gguf.name)
    if not m_shard:
        try:
            total_bytes = target_gguf.stat().st_size + mmproj_bytes
        except OSError as exc:
            return False, f"Failed to stat GGUF model file: {exc}", 0, []
        return True, "", total_bytes, [target_gguf]

    base_name = m_shard.group("base")
    base_low = base_name.lower()
    expected_total = int(m_shard.group("total"))
    if expected_total < 1:
        return (
            False,
            f"Invalid split GGUF shard total in '{target_gguf.name}'.",
            0,
            [],
        )

    parent_dir = target_gguf.parent
    if not parent_dir.is_dir() or parent_dir.is_symlink() or sym_check(str(parent_dir)):
        return False, "Invalid or symlinked GGUF parent directory rejected.", 0, []

    matched_parts: dict[int, tuple[Path, int]] = {}
    try:
        with os.scandir(parent_dir) as it:
            entries = sorted(it, key=lambda e: e.name.lower())
    except OSError as exc:
        return False, f"Failed to scan GGUF shard directory: {exc}", 0, []

    for entry in entries:
        if not entry.name.lower().endswith(".gguf"):
            continue
        m_sib = GGUF_SHARD_RE.match(entry.name)
        if not m_sib or m_sib.group("base").lower() != base_low:
            continue
        sib_path = Path(entry.path)
        if sib_path.is_symlink() or sym_check(str(sib_path)):
            return (
                False,
                f"Invalid or symlinked GGUF shard path rejected: {entry.name}",
                0,
                [],
            )
        if not entry.is_file(follow_symlinks=False):
            continue
        sib_part = int(m_sib.group("part"))
        sib_total = int(m_sib.group("total"))
        if sib_total > expected_total:
            expected_total = sib_total
        if sib_part < 1 or sib_part > expected_total:
            continue
        try:
            sib_size = sib_path.stat().st_size
        except OSError as exc:
            return (
                False,
                f"Failed to stat GGUF shard '{entry.name}': {exc}",
                0,
                [],
            )
        matched_parts.setdefault(sib_part, (sib_path, sib_size))

    missing = [idx for idx in range(1, expected_total + 1) if idx not in matched_parts]
    if missing:
        missing_str = ", ".join(str(idx) for idx in missing)
        return (
            False,
            f"Incomplete split GGUF bundle '{base_name}': missing shard(s) {missing_str} of {expected_total}.",
            0,
            [],
        )

    ordered_shards = [matched_parts[idx][0] for idx in range(1, expected_total + 1)]
    total_bytes = (
        sum(matched_parts[idx][1] for idx in range(1, expected_total + 1))
        + mmproj_bytes
    )
    return True, "", total_bytes, ordered_shards


def assess_install_and_run_readiness(
    model_tag: str,
    target_path: str | None = None,
) -> dict[str, Any]:
    """Gate 1 & Gate 3 combined pre-flight resource check (Disk, GPU backend, VRAM/RAM)."""
    spec = get_model_spec(model_tag)
    size_gb = float(spec.get("size_gb", 0.0)) if spec else 4.0
    runtime = str(spec.get("runtime", "ollama")) if spec else "ollama"
    free_gb = get_disk_free_gb(target_path)
    gpu_info = detect_gpu_backend()

    if runtime == "cloud_free":
        return {
            "model": model_tag,
            "runtime": runtime,
            "install_ready": True,
            "run_ready": True,
            "disk_ok": True,
            "disk_free_gb": free_gb,
            "required_disk_gb": 0.0,
            "gpu_backend": gpu_info["backend"],
            "fit_mode": "CLOUD_FREE",
            "advisory": "Zero disk footprint (runs online via free cloud API).",
        }

    need_runtime_gb = 0.0
    if (
        runtime in ("llama.cpp", "llama.cpp-ternary")
        and find_llama_server_binary() is None
    ):
        need_runtime_gb = 0.25
    elif runtime == "stable-diffusion.cpp" and find_sd_cpp_binary() is None:
        need_runtime_gb = 0.25

    required_disk_gb = round(size_gb + need_runtime_gb + 1.5, 2)
    disk_ok = free_gb >= required_disk_gb
    hw_fit = assess_model_hardware_fit(model_tag, size_gb, vram_mb=gpu_info["vram_mb"])
    ram_ok = (hw_fit.fit_mode != "LOW_HEADROOM_WARN") or (hw_fit.avail_ram_mb >= 2048.0)

    advisories: list[str] = [hw_fit.advisory]
    if not disk_ok:
        advisories.insert(
            0,
            f"Insufficient disk space: need ~{required_disk_gb:.1f} GB (incl. buffer), only {free_gb:.1f} GB free.",
        )
    elif need_runtime_gb > 0:
        advisories.append(
            f"Auto-installs {runtime} ({gpu_info['label']}) sidecar automatically."
        )

    return {
        "model": model_tag,
        "runtime": runtime,
        "size_gb": size_gb,
        "install_ready": bool(disk_ok),
        "run_ready": bool(disk_ok and ram_ok),
        "disk_ok": bool(disk_ok),
        "disk_free_gb": free_gb,
        "required_disk_gb": required_disk_gb,
        "gpu_backend": gpu_info["backend"],
        "gpu_label": gpu_info["label"],
        "fit_mode": hw_fit.fit_mode,
        "avail_ram_mb": hw_fit.avail_ram_mb,
        "vram_mb": hw_fit.vram_mb,
        "recommended_gpu_layers": hw_fit.recommended_gpu_layers,
        "advisory": " | ".join(advisories),
    }


def detect_gpu_backend() -> dict[str, Any]:
    """Detects best GPU acceleration backend (cuda -> vulkan -> cpu)."""
    vram_mb = _detect_nvidia_vram_mb()
    if vram_mb and vram_mb > 0:
        return {
            "backend": "cuda",
            "vram_mb": vram_mb,
            "label": f"NVIDIA CUDA ({vram_mb} MB VRAM)",
        }
    if sys.platform == "win32":
        win_sys = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
        if (win_sys / "vulkan-1.dll").is_file():
            return {"backend": "vulkan", "vram_mb": None, "label": "Vulkan GPU"}
    return {"backend": "cpu", "vram_mb": None, "label": "CPU (AVX2)"}
