"""Local Sidecar Runtime Manager (llama.cpp + stable-diffusion.cpp) facade.

Delegates implementation to cohesive internal submodules under ``research._local_sidecars_pkg``
while preserving full public and internal symbol compatibility on ``research.local_sidecars``.
"""

from __future__ import annotations

import http as http
import http.client as http_client  # noqa: F401
import os as os
import shutil as shutil
import subprocess as subprocess
import sys as sys
import time as time
import urllib as urllib
import urllib.error as urllib_error  # noqa: F401
import urllib.request as urllib_request  # noqa: F401
from pathlib import Path as Path

from research import (
    hardware_deep_probe as hardware_deep_probe,
)
from research import (
    hardware_telemetry as hardware_telemetry,
)
from research import ingest as ingest
from research import model_resource_manager as model_resource_manager
from research import net_guard as net_guard
from research._facade_utils import (
    enable_facade_patch_propagation as _enable_facade_sync,
)
from research._local_sidecars_pkg import (
    catalog as _ls_catalog,
)
from research._local_sidecars_pkg import (
    hardware as _ls_hardware,
)
from research._local_sidecars_pkg import (
    inference as _ls_inference,
)
from research._local_sidecars_pkg import (
    lifecycle as _ls_lifecycle,
)
from research._local_sidecars_pkg.catalog import (
    BONSAI_MODEL_CATALOG as BONSAI_MODEL_CATALOG,
)
from research._local_sidecars_pkg.catalog import (
    FREE_CLOUD_IMAGE_CATALOG as FREE_CLOUD_IMAGE_CATALOG,
)
from research._local_sidecars_pkg.catalog import (
    LLAMA_SIDECAR_ENDPOINT as LLAMA_SIDECAR_ENDPOINT,
)
from research._local_sidecars_pkg.catalog import (
    LOCAL_IMAGE_MODEL_CATALOG as LOCAL_IMAGE_MODEL_CATALOG,
)
from research._local_sidecars_pkg.catalog import (
    SD_SIDECAR_DEFAULT_PORT as SD_SIDECAR_DEFAULT_PORT,
)
from research._local_sidecars_pkg.catalog import (
    _estimate_model_layers as _estimate_model_layers,
)
from research._local_sidecars_pkg.catalog import (
    _estimate_model_size_gb as _estimate_model_size_gb,
)
from research._local_sidecars_pkg.catalog import (
    _find_pinned_binary as _find_pinned_binary,
)
from research._local_sidecars_pkg.catalog import (
    _get_pai_home as _get_pai_home,
)
from research._local_sidecars_pkg.catalog import (
    _has_missing_cuda_runtime_dlls as _has_missing_cuda_runtime_dlls,
)
from research._local_sidecars_pkg.catalog import _log as _log
from research._local_sidecars_pkg.catalog import (
    _validate_loopback_url as _validate_loopback_url,
)
from research._local_sidecars_pkg.catalog import (
    find_llama_server_binary as find_llama_server_binary,
)
from research._local_sidecars_pkg.catalog import (
    find_sd_cpp_binary as find_sd_cpp_binary,
)
from research._local_sidecars_pkg.catalog import (
    get_disk_free_gb as get_disk_free_gb,
)
from research._local_sidecars_pkg.catalog import (
    get_gguf_models_dir as get_gguf_models_dir,
)
from research._local_sidecars_pkg.catalog import (
    get_image_models_dir as get_image_models_dir,
)
from research._local_sidecars_pkg.catalog import (
    get_model_spec as get_model_spec,
)
from research._local_sidecars_pkg.catalog import (
    resolve_storage_root as resolve_storage_root,
)
from research._local_sidecars_pkg.hardware import (
    _ORIG_FIND_NVIDIA_SMI_BINARY as _ORIG_FIND_NVIDIA_SMI_BINARY,
)
from research._local_sidecars_pkg.hardware import (
    _ORIG_QUERY_GPUS_VIA_NVML as _ORIG_QUERY_GPUS_VIA_NVML,
)
from research._local_sidecars_pkg.hardware import (
    _ORIG_SUBPROCESS_RUN as _ORIG_SUBPROCESS_RUN,
)
from research._local_sidecars_pkg.hardware import (
    _UNSET as _UNSET,
)
from research._local_sidecars_pkg.hardware import (
    _VRAM_PROBE_CACHE_ENTRY as _VRAM_PROBE_CACHE_ENTRY,
)
from research._local_sidecars_pkg.hardware import (
    _VRAM_PROBE_CACHE_LOCK as _VRAM_PROBE_CACHE_LOCK,
)
from research._local_sidecars_pkg.hardware import (
    _VRAM_PROBE_INFLIGHT as _VRAM_PROBE_INFLIGHT,
)
from research._local_sidecars_pkg.hardware import (
    _VRAM_PROBE_NEGATIVE_TTL_SEC as _VRAM_PROBE_NEGATIVE_TTL_SEC,
)
from research._local_sidecars_pkg.hardware import (
    _VRAM_PROBE_POSITIVE_TTL_SEC as _VRAM_PROBE_POSITIVE_TTL_SEC,
)
from research._local_sidecars_pkg.hardware import (
    HardwareFitAssessment as HardwareFitAssessment,
)
from research._local_sidecars_pkg.hardware import (
    _detect_nvidia_vram_mb as _detect_nvidia_vram_mb,
)
from research._local_sidecars_pkg.hardware import (
    _detect_nvidia_vram_stats as _detect_nvidia_vram_stats,
)
from research._local_sidecars_pkg.hardware import (
    _extract_max_nvidia_vram_stats as _extract_max_nvidia_vram_stats,
)
from research._local_sidecars_pkg.hardware import (
    _find_nvidia_smi_binary as _find_nvidia_smi_binary,
)
from research._local_sidecars_pkg.hardware import (
    _parse_nvidia_smi_vram_csv as _parse_nvidia_smi_vram_csv,
)
from research._local_sidecars_pkg.hardware import (
    _probe_nvidia_vram_cached as _probe_nvidia_vram_cached,
)
from research._local_sidecars_pkg.hardware import (
    _probe_nvidia_vram_uncached as _probe_nvidia_vram_uncached,
)
from research._local_sidecars_pkg.hardware import (
    _vram_probe_cache_key as _vram_probe_cache_key,
)
from research._local_sidecars_pkg.hardware import (
    assess_install_and_run_readiness as assess_install_and_run_readiness,
)
from research._local_sidecars_pkg.hardware import (
    assess_model_hardware_fit as assess_model_hardware_fit,
)
from research._local_sidecars_pkg.hardware import (
    check_runtime_admission as check_runtime_admission,
)
from research._local_sidecars_pkg.hardware import (
    detect_gpu_backend as detect_gpu_backend,
)
from research._local_sidecars_pkg.hardware import (
    detect_nvidia_vram_metrics as detect_nvidia_vram_metrics,
)
from research._local_sidecars_pkg.hardware import (
    probe_hardware_fit_inputs as probe_hardware_fit_inputs,
)
from research._local_sidecars_pkg.hardware import (
    reset_nvidia_vram_probe_cache as reset_nvidia_vram_probe_cache,
)
from research._local_sidecars_pkg.hardware import (
    resolve_gguf_bundle_for_load as resolve_gguf_bundle_for_load,
)
from research._local_sidecars_pkg.inference import (
    _format_sdcpp_friendly_error as _format_sdcpp_friendly_error,
)
from research._local_sidecars_pkg.inference import _SidecarInferenceMixin
from research._local_sidecars_pkg.lifecycle import _SidecarLifecycleMixin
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
from research.reasoning_effort import (
    is_unsupported_reasoning_param_error as is_unsupported_reasoning_param_error,
)
from research.reasoning_effort import (
    normalize_openai_reasoning_effort as normalize_openai_reasoning_effort,
)
from research.subprocess_win32 import no_window_kwargs as no_window_kwargs


class SidecarRuntimeManager(_SidecarInferenceMixin, _SidecarLifecycleMixin):
    """Manages local llama-server (GGUF) and sd.cpp (image) sidecar processes."""


_enable_facade_sync(
    __name__,
    (_ls_catalog, _ls_hardware, _ls_lifecycle, _ls_inference),
    live_attrs={
        "_VRAM_PROBE_CACHE_ENTRY": _ls_hardware,
        "_VRAM_PROBE_INFLIGHT": _ls_hardware,
    },
)
