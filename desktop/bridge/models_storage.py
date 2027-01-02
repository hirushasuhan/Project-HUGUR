# ruff: noqa: E402
"""Local model deletion, GGUF import/inspection, external GGUF roots, and storage-path migration."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .events import _get_shared_deep_hardware_snapshot
from .lazy import (
    _atomic_io_mod,
    _iter_safe_gguf_files,
    _model_resource_manager_mod,
    _open_ollama_loopback,
    _walk_safe_gguf_files,
    append_log,
    assess_model_hardware_fit,
    get_gguf_models_dir,
    get_image_models_dir,
    get_model_spec,
    ingest,
    inspect_gguf_metadata,
    parse_gguf_quantization,
    workspace_guard,
)
from .logging_store import _log
from .models_catalog import set_installed_image_model
from .models_config import (
    _DESKTOP_CONFIG_LOCK,
    MAX_GGUF_FOLDER_SCAN,
    _has_symlink_or_reparse_component,
    _is_ephemeral_temp_path,
    _load_desktop_config,
    _normalize_fit_badge,
    _validate_external_gguf_path,
    get_model_storage_path,
    get_pai_config_path,
)
from .models_ollama import (
    _register_local_models_cache_invalidator,
    ensure_ollama_server,
    get_all_installed_local_models,
    get_current_model,
    invalidate_local_models_cache,
    set_current_model,
)
from .singletons import _get_active_sidecar_manager, _gguf_indexer, _sidecar_mgr


def _is_safe_relative_entry(entry: str) -> bool:
    """Return True if a manifest-derived relative path entry is safe to join under a root."""
    if not isinstance(entry, str) or not entry or not entry.strip():
        return False
    if any(ord(c) < 32 or ord(c) == 127 for c in entry):
        return False
    if "\\" in entry or entry.startswith("/") or entry.endswith("/"):
        return False
    if (
        len(entry) >= 2
        and entry[0].isascii()
        and entry[0].isalpha()
        and entry[1] == ":"
    ):
        return False
    if Path(entry).is_absolute():
        return False
    parts = entry.split("/")
    if any(pt in ("", ".", "..") for pt in parts):
        return False
    return True


def _is_safe_delete_target(candidate: Path, root: Path) -> bool:
    """Return True if candidate is a non-symlink strict descendant inside resolved root."""
    try:
        root_res = root.resolve()
        if not root_res.is_dir():
            return False
        if candidate.is_symlink() or ingest._is_symlink_or_reparse(str(candidate)):
            return False
        if workspace_guard.has_symlink_component(
            candidate, root=root_res
        ) or workspace_guard.has_symlink_component(candidate, root=root):
            return False
        cand_res = candidate.resolve()
        if not cand_res.is_relative_to(root_res):
            return False
        if cand_res == root_res or os.path.normcase(str(cand_res)) == os.path.normcase(
            str(root_res)
        ):
            return False
        return True
    except (OSError, ValueError):
        return False


def _validate_delete_model_name(model_name: Any) -> tuple[str | None, str | None]:
    """Validate a user-supplied model name for deletion; return (clean_name, error_message)."""
    if not isinstance(model_name, str) or not model_name.strip():
        return None, "Model name cannot be empty."
    if any(ord(c) < 32 or ord(c) == 127 for c in model_name):
        return None, "Invalid model name: control characters are not allowed."

    m_name = model_name.strip()
    if "\\" in m_name:
        return None, "Invalid model name: backslashes are not allowed."
    if m_name.startswith("/") or m_name.endswith("/") or "//" in m_name:
        return (
            None,
            "Invalid model name: leading, trailing, or empty path segments are not allowed.",
        )

    slash_parts = m_name.split("/")
    if any(pt in ("", ".", "..") for pt in slash_parts):
        return None, "Invalid model name: path traversal segments are not allowed."

    last_seg = slash_parts[-1]
    if ":" in last_seg:
        base_name, tag_name = m_name.rsplit(":", 1)
        base_name = base_name.strip()
        tag_name = tag_name.strip()
    else:
        base_name = m_name
        tag_name = "latest"

    if not base_name or base_name.startswith("/") or base_name.endswith("/"):
        return None, "Invalid model name: base model name cannot be empty."
    base_parts = base_name.split("/")
    if any(pt in ("", ".", "..") for pt in base_parts):
        return None, "Invalid model name: path traversal segments are not allowed."

    if not tag_name or "/" in tag_name or "\\" in tag_name or tag_name in (".", ".."):
        return None, "Invalid model name: invalid model tag."

    pure_model = base_parts[-1].lower()
    if pure_model in ("", ".", ".."):
        return None, "Invalid model name: path traversal segments are not allowed."

    return m_name, None


def _purge_ollama_disk_manifests_and_blobs(
    pure_model: str, pure_tag: str, clean_target: str
) -> tuple[int, int, int]:
    """Purge matching Ollama manifests and unreferenced layer blobs across storage roots."""
    freed_bytes = 0
    deleted_manifests = 0
    deleted_blobs = 0
    storage_roots = [
        Path(get_model_storage_path()),
        Path.home() / ".ollama" / "models",
    ]
    seen_roots: set[Path] = set()

    for root_dir in storage_roots:
        try:
            r_res = root_dir.resolve()
            if r_res in seen_roots or not r_res.is_dir():
                continue
            seen_roots.add(r_res)

            manifests_dir = r_res / "manifests"
            blobs_dir = r_res / "blobs"

            if not manifests_dir.is_dir():
                continue

            matching_manifest_files: list[Path] = []
            for f in manifests_dir.rglob("*"):
                if f.is_file():
                    try:
                        rel = f.relative_to(manifests_dir)
                        parts = [p.lower() for p in rel.parts]
                        if len(parts) >= 2:
                            f_model = parts[-2]
                            f_tag = parts[-1]
                            if (
                                (f_model == pure_model and f_tag == pure_tag)
                                or (
                                    f_model == pure_model
                                    and pure_tag == "latest"
                                    and f_tag == "latest"
                                )
                                or (f"{f_model}:{f_tag}" == clean_target)
                            ):
                                matching_manifest_files.append(f)
                    except Exception:
                        _log.debug(
                            "delete_local_model (line 1805) suppressed exception",
                            exc_info=True,
                        )

            digests_to_check: set[str] = set()
            for mf in matching_manifest_files:
                if not _is_safe_delete_target(mf, manifests_dir):
                    continue
                try:
                    data = json.loads(mf.read_text(encoding="utf-8"))
                    cfg = data.get("config", {})
                    if cfg.get("digest"):
                        digests_to_check.add(cfg["digest"])
                    for lay in data.get("layers", []):
                        if lay.get("digest"):
                            digests_to_check.add(lay["digest"])
                    mf.unlink(missing_ok=True)
                    deleted_manifests += 1
                    parent = mf.parent
                    while parent != manifests_dir and _is_safe_delete_target(
                        parent, manifests_dir
                    ):
                        try:
                            parent.rmdir()
                            parent = parent.parent
                        except OSError:
                            break
                except Exception:
                    _log.debug(
                        "delete_local_model (line 1829) suppressed exception",
                        exc_info=True,
                    )

            if digests_to_check and blobs_dir.is_dir():
                active_digests: set[str] = set()
                for remaining_f in manifests_dir.rglob("*"):
                    if remaining_f.is_file() and _is_safe_delete_target(
                        remaining_f, manifests_dir
                    ):
                        try:
                            rem_data = json.loads(
                                remaining_f.read_text(encoding="utf-8")
                            )
                            rem_cfg = rem_data.get("config", {})
                            if rem_cfg.get("digest"):
                                active_digests.add(rem_cfg["digest"])
                            for rem_lay in rem_data.get("layers", []):
                                if rem_lay.get("digest"):
                                    active_digests.add(rem_lay["digest"])
                        except Exception:
                            _log.debug(
                                "delete_local_model (line 1845) suppressed exception",
                                exc_info=True,
                            )

                for d in digests_to_check:
                    if d not in active_digests:
                        if not isinstance(d, str):
                            continue
                        clean_digest = d.replace(":", "-")
                        if "/" in clean_digest or not _is_safe_relative_entry(
                            clean_digest
                        ):
                            continue
                        blob_file = blobs_dir / clean_digest
                        if (
                            _is_safe_delete_target(blob_file, blobs_dir)
                            and blob_file.is_file()
                        ):
                            try:
                                b_size = blob_file.stat().st_size
                                blob_file.unlink(missing_ok=True)
                                freed_bytes += b_size
                                deleted_blobs += 1
                            except Exception:
                                _log.debug(
                                    "delete_local_model (line 1858) suppressed exception",
                                    exc_info=True,
                                )
        except Exception:
            _log.debug(
                "delete_local_model (line 1860) suppressed exception", exc_info=True
            )
    return freed_bytes, deleted_manifests, deleted_blobs


def _purge_sidecar_model_files(
    clean_target: str,
    spec: dict[str, Any] | None,
    matched_gguf: dict[str, Any] | None,
) -> int:
    """Purge managed llama.cpp/image sidecar weight files and manifests for a model."""
    freed_bytes = 0
    managed_gguf_dirs = (
        get_gguf_models_dir(get_model_storage_path()),
        get_image_models_dir(get_model_storage_path()),
        Path.home() / ".pai" / "models" / "gguf",
        Path.home() / ".pai" / "models" / "image",
    )
    _sidecar_mgr.stop_llama_server()
    for base_d in managed_gguf_dirs:
        if not base_d.is_dir():
            continue
        man_f = base_d / f"{clean_target}.manifest.json"
        if _is_safe_delete_target(man_f, base_d) and man_f.is_file():
            try:
                m_data = json.loads(man_f.read_text(encoding="utf-8"))
                for fn in m_data.get("files") or []:
                    fn_str = str(fn)
                    if not _is_safe_relative_entry(fn_str):
                        continue
                    wf = base_d / fn_str
                    if _is_safe_delete_target(wf, base_d) and wf.is_file():
                        freed_bytes += wf.stat().st_size
                        wf.unlink(missing_ok=True)
                man_f.unlink(missing_ok=True)
            except Exception:
                _log.debug(
                    "delete_local_model (line 1894) suppressed exception",
                    exc_info=True,
                )
        elif spec and spec.get("filename"):
            spec_fn = str(spec["filename"])
            if _is_safe_relative_entry(spec_fn):
                wf = base_d / spec_fn
                if _is_safe_delete_target(wf, base_d) and wf.is_file():
                    try:
                        freed_bytes += wf.stat().st_size
                        wf.unlink(missing_ok=True)
                    except Exception:
                        _log.debug(
                            "delete_local_model (line 1902) suppressed exception",
                            exc_info=True,
                        )
        elif matched_gguf and matched_gguf.get("path"):
            cand_p = Path(str(matched_gguf["path"]))
            try:
                if _is_safe_delete_target(cand_p, base_d) and cand_p.is_file():
                    freed_bytes += cand_p.stat().st_size
                    cand_p.unlink(missing_ok=True)
            except Exception:
                _log.debug(
                    "delete_local_model (managed gguf cleanup) suppressed exception",
                    exc_info=True,
                )
    return freed_bytes


def delete_local_model(model_name: str) -> tuple[bool, str]:
    """Uninstall and delete a local model via Ollama API and thoroughly purge disk manifests and layer blobs."""
    m_name, validation_err = _validate_delete_model_name(model_name)
    if validation_err or not m_name:
        return False, validation_err or "Model name cannot be empty."

    clean_target = m_name.lower()
    freed_bytes = 0

    # 1. Parse model base name and tag
    if ":" in m_name.rsplit("/", 1)[-1]:
        base_name, tag_name = m_name.rsplit(":", 1)
        base_name = base_name.strip()
        tag_name = tag_name.strip()
    else:
        base_name = m_name
        tag_name = "latest"

    pure_model = base_name.split("/")[-1].lower()
    pure_tag = tag_name.lower()

    # 2. Invoke Ollama server DELETE /api/delete
    try:
        ensure_ollama_server(timeout=2.0)
        url = "http://127.0.0.1:11434/api/delete"
        payload = json.dumps(
            {
                "name": m_name,
                "model": m_name,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "HUGUR-Desktop/1.5",
            },
            method="DELETE",
        )
        with _open_ollama_loopback(req, timeout=15):
            pass
    except Exception:
        _log.debug("delete_local_model (line 1768) suppressed exception", exc_info=True)

    # 3. Purge disk manifests and unreferenced layer blobs from ALL storage directories
    disk_freed, _, _ = _purge_ollama_disk_manifests_and_blobs(
        pure_model, pure_tag, clean_target
    )
    freed_bytes += disk_freed

    # 4. Clean up any physical folders created by create_physical_model_folder
    try:
        active_storage = Path(get_model_storage_path())
        folder_candidates = [
            active_storage / m_name.replace(":", "_").replace("/", "_"),
            active_storage / m_name.replace(":", "-").replace("/", "-"),
            active_storage / pure_model,
        ]
        for fc in folder_candidates:
            if _is_safe_delete_target(fc, active_storage) and fc.is_dir():
                shutil.rmtree(fc, ignore_errors=True)
    except Exception:
        _log.debug("delete_local_model (line 1874) suppressed exception", exc_info=True)

    # 5. Clean up sidecar weights, manifests, and image model state if applicable (never delete external user GGUFs)
    active_sc = _get_active_sidecar_manager()
    matched_gguf = next(
        (
            gm
            for gm in active_sc.list_installed_gguf_models()
            if gm.get("name", "").lower() == clean_target
        ),
        None,
    )
    if matched_gguf and (
        matched_gguf.get("is_external") or matched_gguf.get("external")
    ):
        return False, (
            f"'{m_name}' belongs to linked external folder '{matched_gguf.get('source_root', '')}'. "
            "Unlink the folder from the Storage banner to remove it without deleting your local files."
        )

    spec = get_model_spec(clean_target)
    if spec or clean_target.startswith("ternary-bonsai") or matched_gguf is not None:
        freed_bytes += _purge_sidecar_model_files(clean_target, spec, matched_gguf)
    if clean_target in (
        "sd-turbo",
        "stable-diffusion-v1-5",
        "sdxl-turbo",
        "flux-1-schnell-q4",
        "pollinations-flux",
        "cloudflare-flux-schnell",
        "hf-flux-schnell",
    ):
        set_installed_image_model(clean_target, is_installed=False)

    invalidate_local_models_cache()

    # 6. Active model fallback if the uninstalled model was active
    cur_m = get_current_model()
    if cur_m and (cur_m.lower() == clean_target or cur_m.lower() == pure_model):
        remaining_models, _ = get_all_installed_local_models()
        if remaining_models:
            set_current_model(remaining_models[0]["name"])
        else:
            set_current_model("")

    freed_gb = round(freed_bytes / (1024**3), 2)
    freed_str = f" Reclaimed {freed_gb} GB of disk space." if freed_gb > 0 else ""
    return True, f"Model '{m_name}' successfully uninstalled.{freed_str}"


def _sanitize_ollama_model_tag(raw_name: str) -> str:
    """Derive a safe lowercase Ollama model tag from a GGUF name or filename stem."""
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", str(raw_name or "").strip().lower())
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip(".-_")
    if not cleaned:
        return "local-gguf"
    return cleaned[:80]


def _validate_gguf_path_safety(raw_path: str) -> tuple[bool, Path | None, str]:
    """Fail-closed path validation rejecting control chars, UNC paths, ADS, reserved names, symlinks, and reparse points."""
    p_str = str(raw_path or "").strip()
    if not p_str:
        return False, None, "Please provide a path to a .gguf file or folder."
    if any(ord(c) < 32 for c in p_str) or "\r" in p_str or "\n" in p_str:
        return (
            False,
            None,
            "Control characters or newlines are not permitted in GGUF paths.",
        )
    if p_str.startswith("\\\\") or p_str.startswith("//"):
        return (
            False,
            None,
            "Network UNC paths are rejected for local GGUF import.",
        )
    if (len(p_str) > 2 and ":" in p_str[2:]) or ingest.has_ads_colon(p_str):
        return False, None, "Reserved device or alternate data stream path rejected."
    p = Path(p_str).expanduser()
    if ingest.is_reserved_device_name(p.name):
        return False, None, "Reserved device or alternate data stream path rejected."
    abs_p = Path(os.path.abspath(str(p)))
    for cand in (abs_p, *abs_p.parents):
        if cand.is_symlink() or ingest._is_symlink_or_reparse(str(cand)):
            return (
                False,
                None,
                "Symlink or reparse point paths are rejected for GGUF import.",
            )
    if not p.exists():
        return False, None, f"Path does not exist: {p_str}"
    return True, p, ""


def _inspect_and_enrich_gguf_file(
    f_path: Path,
    *,
    include_runtime_profile: bool = False,
    hw_snapshot: dict[str, Any] | None = None,
    lowercase_name: bool = False,
    default_native_ctx: int = 0,
    default_error: str = "Invalid GGUF header.",
) -> tuple[dict[str, Any] | None, dict[str, str] | None]:
    """Inspects a local GGUF file header and enriches it with hardware fit and optional runtime profile."""
    meta = inspect_gguf_metadata(f_path)
    if not meta.get("valid"):
        return None, {
            "filename": f_path.name,
            "path": str(f_path),
            "error": str(meta.get("error") or default_error),
        }

    size_gb = float(meta.get("file_size_gb") or 0.0)
    fit_dict: dict[str, Any] = {}
    try:
        fit_dict = assess_model_hardware_fit(
            str(meta.get("name") or f_path.stem), max(0.1, size_gb)
        ).to_dict()
    except Exception:
        _log.debug(
            "_inspect_and_enrich_gguf_file assess_model_hardware_fit failed for %s",
            f_path.name,
            exc_info=True,
        )
        fit_dict = {}

    fit_info: dict[str, Any] = {}
    if include_runtime_profile:
        try:
            prof = _model_resource_manager_mod.solve_optimal_runtime_profile(
                f_path.stem,
                max(size_gb, 0.1),
                hw_snapshot=hw_snapshot,
                gguf_path=f_path,
            )
            fit_info = {
                "fit_mode": prof.get("fit_mode", "HYBRID_GPU_RAM_OFFLOAD"),
                "fit_badge": _normalize_fit_badge(str(prof.get("fit_mode", ""))),
                "recommended_ctx_size": prof.get(
                    "recommended_ctx_size",
                    meta.get("native_ctx", default_native_ctx or 8192),
                ),
                "advisory": prof.get("advisory", ""),
            }
        except Exception as exc:
            append_log(
                f"[GGUFImport] Failed to compute runtime fit profile for {f_path.name}: {exc}"
            )

    model_name = (
        f_path.stem.lower() if lowercase_name else str(meta.get("name") or f_path.stem)
    )
    record: dict[str, Any] = {
        "path": str(f_path.resolve()),
        "filename": f_path.name,
        "name": model_name,
        "suggested_tag": _sanitize_ollama_model_tag(f_path.stem),
        "quantization": parse_gguf_quantization(f_path.name),
        "arch": str(meta.get("arch") or "llama"),
        "num_layers": int(meta.get("num_layers") or 0),
        "native_ctx": int(meta.get("native_ctx") or default_native_ctx),
        "file_size_bytes": int(meta.get("file_size_bytes") or 0),
        "file_size_gb": size_gb,
        "version": int(meta.get("version") or 0),
        "vram_fit": fit_dict,
        **fit_info,
    }
    return record, None


def inspect_local_gguf_target(target_path: str) -> dict[str, Any]:
    """Inspect a local .gguf file or directory using inspect_gguf_metadata without mutating state."""
    ok, p, err = _validate_gguf_path_safety(target_path)
    if not ok or p is None:
        return {"success": False, "error": err, "models": [], "rejected": []}

    candidates: list[Path] = []
    rejected: list[dict[str, str]] = []
    is_dir = p.is_dir()
    if is_dir:
        symlink_paths: list[Path] = []
        candidates, _skipped_symlinks, _capped = _walk_safe_gguf_files(
            p,
            max_depth=2,
            max_files=MAX_GGUF_FOLDER_SCAN,
            rejected_symlinks=symlink_paths,
            is_symlink_fn=ingest._is_symlink_or_reparse,
        )
        for sym_p in symlink_paths:
            if sym_p.suffix.lower() == ".gguf":
                rejected.append(
                    {
                        "filename": sym_p.name,
                        "path": str(sym_p),
                        "error": "Symlink or reparse point rejected.",
                    }
                )
        if not candidates and not rejected:
            return {
                "success": False,
                "error": "No .gguf files found in the selected directory.",
                "models": [],
                "rejected": [],
            }
    elif p.is_file():
        if p.suffix.lower() != ".gguf":
            return {
                "success": False,
                "error": "Selected file must have a .gguf extension.",
                "models": [],
                "rejected": [
                    {
                        "filename": p.name,
                        "path": str(p),
                        "error": "Selected file must have a .gguf extension.",
                    }
                ],
            }
        candidates = [p]
    else:
        return {
            "success": False,
            "error": "Selected path is neither a file nor a directory.",
            "models": [],
            "rejected": [],
        }

    valid_models: list[dict[str, Any]] = []
    for cand in candidates:
        if cand.is_symlink() or ingest._is_symlink_or_reparse(str(cand)):
            rejected.append(
                {
                    "filename": cand.name,
                    "path": str(cand),
                    "error": "Symlink or reparse point rejected.",
                }
            )
            continue
        rec, rej = _inspect_and_enrich_gguf_file(cand)
        if rej is not None:
            rejected.append(rej)
            continue
        if rec is not None:
            valid_models.append(rec)

    if not valid_models:
        first_err = rejected[0]["error"] if rejected else "No valid GGUF files found."
        return {
            "success": False,
            "error": first_err,
            "models": [],
            "rejected": rejected,
        }

    return {
        "success": True,
        "is_directory": is_dir,
        "models": valid_models,
        "rejected": rejected,
    }


def register_gguf_in_ollama(
    gguf_path: Path, model_tag: str, timeout: float = 120.0
) -> tuple[bool, str]:
    """Register a validated local GGUF file in Ollama via POST http://127.0.0.1:11434/api/create."""
    ok, safe_p, err = _validate_gguf_path_safety(str(gguf_path))
    if not ok or safe_p is None:
        return False, err
    meta = inspect_gguf_metadata(safe_p)
    if not meta.get("valid"):
        return False, str(meta.get("error") or "Invalid GGUF header.")

    abs_str = str(safe_p.resolve())
    if any(ord(c) < 32 for c in abs_str) or "\n" in abs_str or "\r" in abs_str:
        return False, "Invalid control or newline character in resolved GGUF path."

    tag = _sanitize_ollama_model_tag(model_tag or safe_p.stem)
    ensure_ollama_server(timeout=6.0)
    payload = json.dumps(
        {
            "name": tag,
            "model": tag,
            "from": abs_str,
            "modelfile": f"FROM {abs_str}",
            "stream": False,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:11434/api/create",
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "HUGUR-Desktop/1.5"},
        method="POST",
    )
    try:
        with _open_ollama_loopback(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            if raw:
                for raw_line in reversed(raw.splitlines()):
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                        if obj.get("error"):
                            return False, f"Ollama registration failed: {obj['error']}"
                        break
                    except Exception:
                        break
        return True, f"Registered '{tag}' in Ollama."
    except Exception as exc:
        return False, f"Could not register '{tag}' in Ollama: {exc}"


def import_local_gguf_models(
    target_path: str,
    runtime: str = "llamacpp",
    custom_name: str = "",
) -> dict[str, Any]:
    """Inspect and register a local GGUF file or directory into Ollama or llama.cpp external_gguf_roots."""
    rt = (runtime or "llamacpp").strip().lower()
    if rt == "llama.cpp":
        rt = "llamacpp"
    if rt not in ("ollama", "llamacpp"):
        return {
            "success": False,
            "error": "Unsupported target runtime. Use 'ollama' or 'llamacpp'.",
        }

    inspected = inspect_local_gguf_target(target_path)
    if not inspected.get("success"):
        return {
            "success": False,
            "error": inspected.get("error") or "GGUF inspection failed.",
            "models": [],
            "registered": [],
            "imported": [],
            "rejected": inspected.get("rejected") or [],
        }

    models = inspected["models"]
    rejected = inspected.get("rejected") or []
    registered: list[dict[str, Any]] = []
    errors: list[str] = []

    if rt == "ollama":
        for m in models:
            tag = (
                _sanitize_ollama_model_tag(custom_name)
                if (custom_name and len(models) == 1)
                else m["suggested_tag"]
            )
            ok_reg, msg_reg = register_gguf_in_ollama(Path(m["path"]), tag)
            if ok_reg:
                registered.append({**m, "registered_name": tag, "runtime": "ollama"})
            else:
                errors.append(msg_reg)
        if not registered:
            return {
                "success": False,
                "error": errors[0] if errors else "Failed to register GGUF model(s).",
                "runtime": rt,
                "registered": [],
                "imported": [],
                "rejected": rejected,
                "errors": errors,
            }
        invalidate_local_models_cache()
        names_str = ", ".join(r["registered_name"] for r in registered[:3])
        if len(registered) > 3:
            names_str += f" (+{len(registered) - 3} more)"
        return {
            "success": True,
            "runtime": "ollama",
            "registered": registered,
            "imported": registered,
            "rejected": rejected,
            "errors": errors,
            "message": f"Registered {len(registered)} model(s) in Ollama: {names_str}",
        }

    # Zero-copy llama.cpp watch folder persistence in ~/.pai/gguf_index.json (LocalGGUFIndexer)
    p_target = Path(target_path.strip()).expanduser()
    if p_target.is_file():
        ok_p, _, err_p = _validate_gguf_path_safety(str(p_target.parent))
        if not ok_p:
            return {
                "success": False,
                "error": f"Parent folder rejected: {err_p}",
                "runtime": "llama.cpp",
                "registered": [],
                "imported": [],
                "rejected": rejected,
                "errors": [err_p],
            }
        target_root = p_target.parent.resolve()
    else:
        target_root = p_target.resolve()

    ok_persist, err_persist = _persist_external_gguf_root(target_root)
    if not ok_persist:
        return {
            "success": False,
            "error": err_persist,
            "runtime": "llama.cpp",
            "registered": [],
            "imported": [],
            "rejected": rejected,
            "errors": [err_persist],
        }

    for m in models:
        tag = Path(m["filename"]).stem.lower()
        registered.append({**m, "registered_name": tag, "runtime": "llama.cpp"})

    names_str = ", ".join(r["registered_name"] for r in registered[:3])
    if len(registered) > 3:
        names_str += f" (+{len(registered) - 3} more)"
    return {
        "success": True,
        "runtime": "llama.cpp",
        "persistence": "gguf_index.watch_folders",
        "root": str(target_root),
        "roots": list_external_gguf_roots_info(),
        "watch_folders": _gguf_indexer.list_watch_folders(),
        "registered": registered,
        "imported": registered,
        "rejected": rejected,
        "errors": errors,
        "message": f"Linked {len(registered)} model(s) from {target_root} in llama.cpp sidecar (zero-copy): {names_str}",
    }


def set_model_storage_path(new_path: str) -> bool:
    """Update active models storage path in config, process environment and Windows registry.

    FINDING-02 / T109: Uses winreg API instead of PowerShell to avoid command injection.
    Rejects control characters, UNC network paths, ADS colons, reserved device names,
    relative paths, non-directory files, and leaf or ancestor symlinks/reparse points.
    """
    try:
        clean = (new_path or "").strip()
        if workspace_guard.validate_path_syntax(clean) is not None:
            return False
        if clean.startswith("\\\\") or clean.startswith("//"):
            return False
        p_raw = Path(clean).expanduser()
        if not p_raw.is_absolute():
            return False
        if _has_symlink_or_reparse_component(p_raw):
            return False
        if os.path.lexists(str(p_raw)) and not p_raw.is_dir():
            return False
        p_dir = p_raw.resolve()
        if p_dir.exists() and not p_dir.is_dir():
            return False
        p_dir.mkdir(parents=True, exist_ok=True)
        (p_dir / "manifests").mkdir(parents=True, exist_ok=True)
        (p_dir / "blobs").mkdir(parents=True, exist_ok=True)
        os.environ["OLLAMA_MODELS"] = str(p_dir)
        cfg_path = get_pai_config_path()
        data = {}
        if cfg_path.is_file():
            try:
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        data["models_path"] = str(p_dir)
        if not _is_ephemeral_temp_path(str(p_dir)):
            known = [
                str(r)
                for r in (data.get("known_storage_roots") or [])
                if str(r or "").strip()
            ]
            norm_new = os.path.normcase(str(p_dir))
            if not any(os.path.normcase(r) == norm_new for r in known):
                known.insert(0, str(p_dir))
            data["known_storage_roots"] = known[:8]
        _atomic_io_mod.atomic_write_json(cfg_path, data, indent=2)
        invalidate_local_models_cache()
        if sys.platform == "win32" and os.environ.get("PAI_DISABLE_WINREG") != "1":
            try:
                import winreg

                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Environment",
                    0,
                    winreg.KEY_SET_VALUE,
                ) as key:
                    winreg.SetValueEx(
                        key, "OLLAMA_MODELS", 0, winreg.REG_EXPAND_SZ, str(p_dir)
                    )
            except Exception:
                _log.debug(
                    "set_model_storage_path (line 2296) suppressed exception",
                    exc_info=True,
                )
        return True
    except Exception:
        return False


def migrate_external_gguf_roots_to_indexer(
    indexer: Any | None = None,
    cfg_path: Path | None = None,
) -> dict[str, Any]:
    """Idempotently migrates legacy external_gguf_roots from ~/.pai/desktop_config.json into LocalGGUFIndexer."""
    target_indexer = indexer if indexer is not None else _gguf_indexer
    p_cfg = cfg_path if cfg_path is not None else get_pai_config_path()
    result: dict[str, Any] = {
        "migrated": [],
        "skipped_existing": [],
        "rejected": [],
        "errors": [],
        "cleaned_config": False,
    }
    if not p_cfg.is_file():
        return result

    with _DESKTOP_CONFIG_LOCK:
        try:
            data = json.loads(p_cfg.read_text(encoding="utf-8"))
        except Exception:
            _log.debug(
                "migrate_external_gguf_roots_to_indexer: failed to read %s",
                p_cfg,
                exc_info=True,
            )
            return result
        if not isinstance(data, dict) or "external_gguf_roots" not in data:
            return result
        raw_roots = data.get("external_gguf_roots")
        if not isinstance(raw_roots, list):
            return result

        existing_norm: set[str] = {
            os.path.normcase(str(wf.get("path") or ""))
            for wf in target_indexer.list_watch_folders()
        }
        failed_roots: list[str] = []
        for entry in raw_roots:
            r_s = str(entry or "").strip()
            if not r_s:
                continue
            ok, err, p_raw = _validate_external_gguf_path(r_s)
            if not ok or p_raw is None or not p_raw.is_dir():
                result["rejected"].append(
                    {"path": r_s, "error": err or "Invalid directory"}
                )
                continue
            resolved_str = str(p_raw.resolve())
            norm = os.path.normcase(resolved_str)
            if norm in existing_norm:
                result["skipped_existing"].append(resolved_str)
                continue
            try:
                add_res = target_indexer.add_watch_folder(resolved_str, scan_now=True)
                if add_res.get("success"):
                    existing_norm.add(norm)
                    result["migrated"].append(resolved_str)
                else:
                    err_msg = str(add_res.get("error") or "add_watch_folder failed")
                    if "limit" in err_msg.lower():
                        failed_roots.append(r_s)
                        result["errors"].append({"path": r_s, "error": err_msg})
                    else:
                        result["rejected"].append({"path": r_s, "error": err_msg})
            except OSError as exc:
                failed_roots.append(r_s)
                result["errors"].append({"path": r_s, "error": str(exc)})

        if not failed_roots:
            data.pop("external_gguf_roots", None)
            try:
                _atomic_io_mod.atomic_write_json(
                    p_cfg, data, indent=2, ensure_ascii=False
                )
                result["cleaned_config"] = True
            except OSError as exc:
                result["errors"].append({"path": str(p_cfg), "error": str(exc)})
        else:
            data["external_gguf_roots"] = failed_roots
            try:
                _atomic_io_mod.atomic_write_json(
                    p_cfg, data, indent=2, ensure_ascii=False
                )
            except OSError as exc:
                result["errors"].append({"path": str(p_cfg), "error": str(exc)})

    if result["migrated"]:
        invalidate_local_models_cache()
    return result


def save_external_gguf_roots(roots: list[str]) -> bool:
    """Atomically persists external_gguf_roots list into ~/.pai/desktop_config.json (legacy helper)."""
    cfg_path = get_pai_config_path()
    with _DESKTOP_CONFIG_LOCK:
        try:
            data = _load_desktop_config()
            data["external_gguf_roots"] = list(roots)
            _atomic_io_mod.atomic_write_json(
                cfg_path, data, indent=2, ensure_ascii=False
            )
            return True
        except Exception:
            _log.debug(
                "save_external_gguf_roots failed to persist %s",
                cfg_path,
                exc_info=True,
            )
            return False


_GGUF_ROOT_SCAN_CACHE_LOCK = threading.Lock()
_GGUF_ROOT_SCAN_CACHE: OrderedDict[tuple[str, int], tuple[float, int]] = OrderedDict()
_GGUF_ROOT_SCAN_CACHE_TTL: float = 20.0
_GGUF_ROOT_SCAN_CACHE_MAX: int = 256
_GGUF_ROOT_SCAN_GENERATION: int = 0


def _invalidate_gguf_root_scan_cache() -> None:
    """Clear cached per-root GGUF fallback scan counts."""
    global _GGUF_ROOT_SCAN_GENERATION
    with _GGUF_ROOT_SCAN_CACHE_LOCK:
        _GGUF_ROOT_SCAN_CACHE.clear()
        _GGUF_ROOT_SCAN_GENERATION += 1


_register_local_models_cache_invalidator(_invalidate_gguf_root_scan_cache)


def list_external_gguf_roots_info(
    force_refresh: bool = False,
) -> list[dict[str, Any]]:
    """Lists all persisted watch folders from LocalGGUFIndexer with valid GGUF counts (backward-compatible schema)."""
    info: list[dict[str, Any]] = []
    try:
        watch_folders = _gguf_indexer.list_watch_folders()
    except Exception:
        _log.debug("list_external_gguf_roots_info suppressed exception", exc_info=True)
        return info
    for wf in watch_folders:
        root_str = str(wf.get("path") or "").strip()
        if not root_str:
            continue
        root_p = Path(root_str)
        ok, _, p_raw = _validate_external_gguf_path(root_str)
        if not ok or p_raw is None or not p_raw.is_dir():
            continue
        valid_cnt = int(wf.get("model_count") or 0)
        if (
            valid_cnt == 0
            and root_p.is_dir()
            and not ingest._is_symlink_or_reparse(str(root_p))
        ):
            cache_key: tuple[str, int] | None = None
            try:
                st = os.stat(root_p)
                resolved_root = str(root_p.resolve())
                mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
                cache_key = (resolved_root, mtime_ns)
            except OSError:
                cache_key = None

            cached_cnt: int | None = None
            scan_gen = 0
            with _GGUF_ROOT_SCAN_CACHE_LOCK:
                scan_gen = _GGUF_ROOT_SCAN_GENERATION
                if cache_key is not None and not force_refresh:
                    entry = _GGUF_ROOT_SCAN_CACHE.get(cache_key)
                    if entry is not None:
                        ts, cnt = entry
                        if (time.monotonic() - ts) < _GGUF_ROOT_SCAN_CACHE_TTL:
                            _GGUF_ROOT_SCAN_CACHE.move_to_end(cache_key)
                            cached_cnt = cnt
                        else:
                            _GGUF_ROOT_SCAN_CACHE.pop(cache_key, None)

            if cached_cnt is not None:
                valid_cnt = cached_cnt
            else:
                for f in _iter_safe_gguf_files(root_p, max_depth=3):
                    meta = _model_resource_manager_mod.inspect_gguf_metadata(f)
                    if meta.get("valid"):
                        valid_cnt += 1
                if cache_key is not None:
                    with _GGUF_ROOT_SCAN_CACHE_LOCK:
                        if _GGUF_ROOT_SCAN_GENERATION == scan_gen:
                            _GGUF_ROOT_SCAN_CACHE[cache_key] = (
                                time.monotonic(),
                                valid_cnt,
                            )
                            _GGUF_ROOT_SCAN_CACHE.move_to_end(cache_key)
                            while (
                                len(_GGUF_ROOT_SCAN_CACHE) > _GGUF_ROOT_SCAN_CACHE_MAX
                            ):
                                _GGUF_ROOT_SCAN_CACHE.popitem(last=False)
        info.append(
            {
                "path": root_str,
                "name": wf.get("label") or root_p.name or root_str,
                "gguf_count": valid_cnt,
                "exists": bool(wf.get("exists", root_p.is_dir())),
            }
        )
    return info


def _persist_external_gguf_root(
    target_root: Path, *, hw_snapshot: dict[str, Any] | None = None
) -> tuple[bool, str]:
    """Persists target_root in LocalGGUFIndexer (~/.pai/gguf_index.json) and invalidates the local models cache."""
    try:
        wf_res = _gguf_indexer.add_watch_folder(
            str(target_root), scan_now=True, hw_snapshot=hw_snapshot
        )
    except OSError as exc:
        return (
            False,
            f"Failed to persist external GGUF folder in gguf_index.json: {exc}",
        )
    if not wf_res.get("success"):
        return (
            False,
            wf_res.get("error")
            or "Failed to persist external GGUF folder in gguf_index.json.",
        )
    invalidate_local_models_cache()
    return True, ""


def import_external_gguf_path(
    raw_path: str, *, persist: bool = True
) -> tuple[int, dict[str, Any]]:
    """Validates and optionally registers an external local GGUF file or directory (zero-copy)."""
    ok, err, p_raw = _validate_external_gguf_path(raw_path)
    if not ok or p_raw is None:
        return 400, {"success": False, "error": err}

    snap = None
    try:
        snap = _get_shared_deep_hardware_snapshot(cpu_sample_ms=10, fresh=False)
    except Exception:
        snap = None

    imported: list[dict[str, Any]] = []
    rejected: list[dict[str, str]] = []

    if p_raw.is_file():
        if p_raw.suffix.lower() != ".gguf":
            return 400, {
                "success": False,
                "error": f"Selected file '{p_raw.name}' does not have a .gguf extension.",
            }
        parent_dir = p_raw.parent
        ok_p, err_p, _ = _validate_external_gguf_path(str(parent_dir))
        if not ok_p:
            return 400, {"success": False, "error": f"Parent folder rejected: {err_p}"}
        rec, rej = _inspect_and_enrich_gguf_file(
            p_raw,
            include_runtime_profile=True,
            hw_snapshot=snap,
            lowercase_name=True,
            default_native_ctx=8192,
            default_error="Header validation failed",
        )
        if rej is not None or rec is None:
            err_msg = (rej or {}).get("error", "Header validation failed")
            return 400, {
                "success": False,
                "error": f"Invalid GGUF file '{p_raw.name}': {err_msg}",
                "rejected": [
                    {
                        "filename": p_raw.name,
                        "error": err_msg,
                    }
                ],
            }
        imported.append(rec)
        target_root = parent_dir.resolve()
    elif p_raw.is_dir():
        target_root = p_raw.resolve()
        candidates = _iter_safe_gguf_files(target_root, max_depth=3)
        if not candidates:
            return 400, {
                "success": False,
                "error": f"No readable non-symlink .gguf files found in '{target_root}'.",
            }
        for f in candidates:
            rec, rej = _inspect_and_enrich_gguf_file(
                f,
                include_runtime_profile=True,
                hw_snapshot=snap,
                lowercase_name=True,
                default_native_ctx=8192,
                default_error="Corrupted or non-GGUF header",
            )
            if rec is not None:
                imported.append(rec)
            elif rej is not None:
                rejected.append(rej)
        if not imported:
            reasons = "; ".join(f"{r['filename']}: {r['error']}" for r in rejected[:5])
            return 400, {
                "success": False,
                "error": f"All .gguf files in '{target_root}' failed header validation ({reasons}).",
                "rejected": rejected,
            }
    else:
        return 400, {
            "success": False,
            "error": "Selected path is neither a regular file nor a directory.",
        }

    if not persist:
        return 200, {
            "success": True,
            "action": "inspect",
            "is_directory": p_raw.is_dir(),
            "root": str(target_root),
            "models": imported,
            "imported": imported,
            "rejected": rejected,
        }

    ok_persist, err_persist = _persist_external_gguf_root(target_root, hw_snapshot=snap)
    if not ok_persist:
        return 500, {
            "success": False,
            "error": err_persist,
        }

    return 200, {
        "success": True,
        "action": "link_root",
        "runtime": "llamacpp",
        "persistence": "gguf_index.watch_folders",
        "root": str(target_root),
        "imported": imported,
        "registered": imported,
        "rejected": rejected,
        "roots": list_external_gguf_roots_info(),
        "watch_folders": _gguf_indexer.list_watch_folders(),
    }


def unlink_external_gguf_root(raw_path: str) -> tuple[int, dict[str, Any]]:
    """Unlinks a watch folder from LocalGGUFIndexer (~/.pai/gguf_index.json) without deleting any files on disk."""
    clean = (raw_path or "").strip()
    if not clean:
        return 400, {"success": False, "error": "Folder path is required to unlink."}

    existing = [str(wf.get("path") or "") for wf in _gguf_indexer.list_watch_folders()]
    target_variants: set[str] = {
        os.path.normcase(os.path.abspath(os.path.expanduser(clean)))
    }
    try:
        target_variants.add(os.path.normcase(str(Path(clean).expanduser().resolve())))
    except OSError:
        _log.debug(
            "unlink_external_gguf_root: resolve failed for target %r",
            clean,
            exc_info=True,
        )

    matched_root: str | None = None
    for r in existing:
        r_variants: set[str] = {os.path.normcase(os.path.abspath(r))}
        try:
            r_variants.add(os.path.normcase(str(Path(r).resolve())))
        except OSError:
            _log.debug(
                "unlink_external_gguf_root: resolve failed for root %r",
                r,
                exc_info=True,
            )
        if r_variants & target_variants:
            matched_root = r
            break

    if matched_root is None:
        return 404, {
            "success": False,
            "error": f"Linked GGUF folder not found: {clean}",
        }

    try:
        rm_res = _gguf_indexer.remove_watch_folder(matched_root)
    except OSError as exc:
        return 500, {
            "success": False,
            "error": f"Failed to persist updated watch folders in gguf_index.json: {exc}",
            "roots": list_external_gguf_roots_info(),
        }

    if not rm_res.get("success") or not rm_res.get("removed"):
        return 500, {
            "success": False,
            "error": rm_res.get("error")
            or "Failed to persist updated watch folders in gguf_index.json.",
            "roots": list_external_gguf_roots_info(),
        }

    invalidate_local_models_cache()

    try:
        active_gguf = getattr(_sidecar_mgr, "_loaded_model_path", None) or getattr(
            _sidecar_mgr, "_active_gguf_path", None
        )
        if active_gguf is not None and Path(active_gguf).resolve().is_relative_to(
            Path(matched_root).resolve()
        ):
            _sidecar_mgr.stop_llama_server()
    except Exception as exc:
        append_log(
            f"[GGUFImport] Failed to stop active llama-server after unlinking {matched_root}: {exc}"
        )

    return 200, {
        "success": True,
        "removed": matched_root,
        "roots": list_external_gguf_roots_info(),
        "watch_folders": rm_res.get("watch_folders")
        or _gguf_indexer.list_watch_folders(),
    }
