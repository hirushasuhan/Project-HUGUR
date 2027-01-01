# ruff: noqa: E402
"""Desktop model/storage configuration, privacy preferences, RAG settings, and project metadata."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .events import _DEEP_HW_SNAPSHOT_COORDINATOR
from .lazy import (
    _atomic_io_mod,
    _connected_folders_mgr,
    _LazySymbolProxy,
    _model_hub_mod,
    get_user_config_path,
    ingest,
    is_factcheck_enabled,
    is_internet_enabled,
    iterative_retrieve_workspace_context,
    load_user_config,
    memory_optimizer,
    set_factcheck_enabled,
    set_internet_enabled,
    workspace_guard,
)
from .logging_store import _log
from .singletons import (
    _gguf_indexer,
    _plugin_mgr,
    register_model_storage_root_provider,
    register_sidecar_roots_sync_provider,
)
from .state import runtime_state


def _invalidate_deep_hardware_snapshot_cache() -> None:
    _DEEP_HW_SNAPSHOT_COORDINATOR.invalidate()
    runtime_state.hardware_cache = None
    runtime_state.hardware_cache_ts = 0.0


def _is_truthy_query_flag(query_params: dict[str, list[str]] | None, key: str) -> bool:
    if not query_params:
        return False
    raw = str((query_params.get(key) or [""])[0] or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


_ALLOWED_HW_RESOURCE_PROFILES: tuple[str, ...] = (
    "auto_balanced",
    "max_context",
    "max_speed",
    "qlora_training_guard",
)


def _get_saved_hw_resource_profile() -> str:
    try:
        saved = (
            str(
                load_user_config(get_user_config_path()).get(
                    "hw_resource_profile", "auto_balanced"
                )
                or "auto_balanced"
            )
            .strip()
            .lower()
        )
        return saved if saved in _ALLOWED_HW_RESOURCE_PROFILES else "auto_balanced"
    except Exception:
        _log.debug(
            "_get_saved_hw_resource_profile suppressed exception",
            exc_info=True,
        )
        return "auto_balanced"


def _resolve_hw_resource_profile(
    query_params: dict[str, list[str]] | None,
    *,
    fallback_to_saved: bool = True,
) -> str:
    req_prof = (
        str(((query_params or {}).get("profile") or [""])[0] or "").strip().lower()
    )
    if req_prof in _ALLOWED_HW_RESOURCE_PROFILES:
        return req_prof
    return _get_saved_hw_resource_profile() if fallback_to_saved else "auto_balanced"


def get_projects_config_path() -> Path:
    p = Path.home() / ".pai" / "projects.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def load_projects_data() -> dict[str, Any]:
    cfg = get_projects_config_path()
    if cfg.is_file():
        try:
            return json.loads(cfg.read_text(encoding="utf-8"))
        except Exception:
            _log.debug(
                "load_projects_data (line 1462) suppressed exception", exc_info=True
            )
    return {"active_project": "", "projects": []}


def save_projects_data(data: dict[str, Any]) -> None:
    cfg = get_projects_config_path()
    cfg.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def get_current_project_path() -> str:
    """Return the active project workspace path from projects.json, or an empty string."""
    data = load_projects_data()
    if isinstance(data, dict):
        return str(data.get("active_project") or "").strip()
    return ""


def get_project_codebase_context(
    folder_path: Path, max_chars: int = 12000, query: str = ""
) -> str:
    """Collect snippets of code from active project folder using iterative retrieval.

    FINDING-08: Skips symlinks/reparse points, filters secret files (.env, credentials,
    cloud_ai.json, private keys), scans content with ingest.scan_secret_content, and
    wraps snippets in ingest.wrap_untrusted_envelope with nonce.
    """
    return iterative_retrieve_workspace_context(
        folder_path, query=query, max_chars=max_chars
    )


SKILLS_CATALOG = [
    {
        "id": "factcheck",
        "name": "Live Fact-Checking Engine",
        "description": "Decomposes model answers into factual statements and verifies them against live web citations with confidence scores.",
        "category": "Reasoning & Grounding",
        "icon": "shield",
        "enabled": True,
    },
    {
        "id": "internet",
        "name": "Live Real-Time Web & Weather",
        "description": "Enables the assistant to query real-time Open-Meteo weather telemetry and privacy-preserving DuckDuckGo web grounding.",
        "category": "External Tools",
        "icon": "globe",
        "enabled": True,
    },
    {
        "id": "ai_team",
        "name": "Autonomous AI Engineering Team",
        "description": "IEEE / FIPA-ACL compliant 4-role multi-agent team (PM, Senior Architect, Specialist, QA Auditor) for end-to-end SDLC sprints.",
        "category": "Multi-Agent System",
        "icon": "users",
        "enabled": True,
    },
    {
        "id": "project_workspace",
        "name": "Project Workspace Context",
        "description": "Grounds chats directly in your active project files, allowing code analysis, in-app file editing, and automated sync.",
        "category": "Development",
        "icon": "folder",
        "enabled": True,
    },
    {
        "id": "image_gen",
        "name": "Neural Image Synthesis",
        "description": "Direct text-to-image synthesis using Google Imagen 3 and OpenAI DALL-E 3 with instant chat preview & PNG download.",
        "category": "Creative & Vision",
        "icon": "image",
        "enabled": True,
    },
    {
        "id": "antigravity",
        "name": "Antigravity Autonomous Supervisor",
        "description": "Multi-turn autonomous task runner that decomposes goals, executes tools, and verifies deliverables.",
        "category": "Agent Automation",
        "icon": "layers",
        "enabled": True,
    },
    {
        "id": "router",
        "name": "Adaptive Model Router",
        "description": "Hardware-calibrated routing engine matching queries to best-fit local and cloud models based on task and RAM.",
        "category": "Core Architecture",
        "icon": "cpu",
        "enabled": True,
    },
]


INSTALLED_IMAGE_MODELS_PATH = Path.home() / ".pai" / "installed_image_models.json"


def _pai_state_dir() -> Path:
    cfg_dir = os.environ.get("PAI_CONFIG_DIR", "").strip()
    base = Path(cfg_dir) if cfg_dir else (Path.home() / ".pai")
    base.mkdir(parents=True, exist_ok=True)
    return base


def _get_installed_image_models_path() -> Path:
    if os.environ.get("PAI_CONFIG_DIR", "").strip():
        return _pai_state_dir() / "installed_image_models.json"
    return INSTALLED_IMAGE_MODELS_PATH


def get_installed_image_models() -> list[dict[str, Any]]:
    p = _get_installed_image_models_path()
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception:
            _log.debug(
                "get_installed_image_models (line 1565) suppressed exception",
                exc_info=True,
            )
    return []


_EMBEDDING_MODEL_TOKENS = _LazySymbolProxy(memory_optimizer, "EMBEDDING_MODEL_TOKENS")


def get_rag_char_budget(override: Any = None) -> int:
    """Return the character threshold above which chat switches from verbatim injection to RAG."""
    default_budget = 12000
    if override is not None:
        try:
            val = int(override)
            if val > 0:
                return val
        except (TypeError, ValueError):
            pass
    env_val = os.environ.get("PAI_RAG_CHAR_BUDGET", "").strip()
    if env_val:
        try:
            val = int(env_val)
            if val > 0:
                return val
        except ValueError:
            pass
    try:
        cfg_path = get_pai_config_path()
        if cfg_path.is_file():
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg_budget = cfg.get("rag_char_budget")
            if cfg_budget is not None and int(cfg_budget) > 0:
                return int(cfg_budget)
    except Exception:
        _log.debug(
            "get_rag_char_budget: failed reading desktop_config.json", exc_info=True
        )
    return default_budget


RAG_CHUNK_SIZE_MIN = 200
RAG_CHUNK_SIZE_MAX = 8000
RAG_TOP_K_MIN = 1
RAG_TOP_K_MAX = 12
RAG_SEARCH_MODES = ("hybrid", "keyword")
RAG_SETTINGS_DEFAULTS: dict[str, Any] = {
    "chunk_size": 1200,
    "chunk_overlap": 200,
    "top_k": 6,
    "search_mode": "hybrid",
}


def _parse_strict_int(raw: Any, field_name: str) -> tuple[int | None, str | None]:
    if isinstance(raw, bool) or raw is None:
        return None, f"{field_name} must be an integer."
    if isinstance(raw, int):
        return raw, None
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped and (
            stripped.isdigit() or (stripped.startswith("-") and stripped[1:].isdigit())
        ):
            return int(stripped), None
    return None, f"{field_name} must be an integer."


def get_rag_settings() -> dict[str, Any]:
    """Read validated global RAG defaults from desktop_config.json."""
    settings = dict(RAG_SETTINGS_DEFAULTS)
    try:
        cfg_path = get_pai_config_path()
        if cfg_path.is_file():
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(cfg, dict):
                cs, cs_err = _parse_strict_int(cfg.get("rag_chunk_size"), "chunk_size")
                if (
                    cs_err is None
                    and cs is not None
                    and RAG_CHUNK_SIZE_MIN <= cs <= RAG_CHUNK_SIZE_MAX
                ):
                    settings["chunk_size"] = cs
                co, co_err = _parse_strict_int(
                    cfg.get("rag_chunk_overlap"), "chunk_overlap"
                )
                max_overlap = settings["chunk_size"] // 2
                if (
                    co_err is None
                    and co is not None
                    and 0 <= co <= max_overlap
                    and co < settings["chunk_size"]
                ):
                    settings["chunk_overlap"] = co
                elif settings["chunk_overlap"] > max_overlap:
                    settings["chunk_overlap"] = max_overlap
                tk, tk_err = _parse_strict_int(cfg.get("rag_top_k"), "top_k")
                if (
                    tk_err is None
                    and tk is not None
                    and RAG_TOP_K_MIN <= tk <= RAG_TOP_K_MAX
                ):
                    settings["top_k"] = tk
                sm = str(cfg.get("rag_search_mode") or "").strip().lower()
                if sm in RAG_SEARCH_MODES:
                    settings["search_mode"] = sm
    except Exception:
        _log.debug(
            "get_rag_settings: failed reading desktop_config.json", exc_info=True
        )
    return settings


def validate_rag_settings(
    payload: dict[str, Any], current: dict[str, Any] | None = None
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate partial or full RAG settings payload with clear error messages."""
    if not isinstance(payload, dict):
        return None, "Settings payload must be a JSON object."
    base = dict(current) if current is not None else get_rag_settings()

    if "chunk_size" in payload:
        cs, err = _parse_strict_int(payload.get("chunk_size"), "Chunk Size")
        if err is not None or cs is None:
            return None, err or "Chunk Size must be an integer."
        if cs < RAG_CHUNK_SIZE_MIN or cs > RAG_CHUNK_SIZE_MAX:
            return (
                None,
                f"Chunk Size must be between {RAG_CHUNK_SIZE_MIN} and {RAG_CHUNK_SIZE_MAX} characters.",
            )
        base["chunk_size"] = cs

    if "chunk_overlap" in payload:
        co, err = _parse_strict_int(payload.get("chunk_overlap"), "Chunk Overlap")
        if err is not None or co is None:
            return None, err or "Chunk Overlap must be an integer."
        if co < 0:
            return None, "Chunk Overlap must be 0 or greater."
        base["chunk_overlap"] = co

    if base["chunk_overlap"] >= base["chunk_size"]:
        return (
            None,
            f"Chunk Overlap ({base['chunk_overlap']}) must be smaller than Chunk Size ({base['chunk_size']}).",
        )
    max_overlap = base["chunk_size"] // 2
    if base["chunk_overlap"] > max_overlap:
        return (
            None,
            f"Chunk Overlap ({base['chunk_overlap']}) cannot exceed half of Chunk Size ({max_overlap}).",
        )

    if "top_k" in payload:
        tk, err = _parse_strict_int(payload.get("top_k"), "Top K")
        if err is not None or tk is None:
            return None, err or "Top K must be an integer."
        if tk < RAG_TOP_K_MIN or tk > RAG_TOP_K_MAX:
            return (
                None,
                f"Top K must be between {RAG_TOP_K_MIN} and {RAG_TOP_K_MAX} passages.",
            )
        base["top_k"] = tk

    if "search_mode" in payload:
        sm = str(payload.get("search_mode") or "").strip().lower()
        if sm not in RAG_SEARCH_MODES:
            return (
                None,
                "Search Mode must be either 'hybrid' or 'keyword'.",
            )
        base["search_mode"] = sm

    return base, None


def save_rag_settings(
    payload: dict[str, Any],
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate and atomically persist global RAG settings into desktop_config.json."""
    validated, err = validate_rag_settings(payload)
    if err is not None or validated is None:
        return None, err or "Invalid RAG settings."
    ok = _save_desktop_config(
        {
            "rag_chunk_size": validated["chunk_size"],
            "rag_chunk_overlap": validated["chunk_overlap"],
            "rag_top_k": validated["top_k"],
            "rag_search_mode": validated["search_mode"],
        }
    )
    if not ok:
        return None, "Failed to persist RAG settings to desktop_config.json."
    return validated, None


def get_mcp_config_path() -> Path:
    p = Path.home() / ".pai" / "mcp_servers.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def load_plugins_list(
    project_path: str = "", include_external: bool = False
) -> list[dict[str, Any]]:
    custom_plugins = _plugin_mgr.load_all_custom_plugins(
        project_path=project_path, include_external=include_external
    )
    all_plugins = []
    for s in SKILLS_CATALOG:
        enriched = dict(s)
        if enriched.get("id") == "internet":
            enriched["enabled"] = is_internet_enabled()
        elif enriched.get("id") == "factcheck":
            enriched["enabled"] = is_factcheck_enabled()
        enriched.setdefault("trust_score", 100)
        enriched.setdefault("trust_badge", "CORE")
        enriched.setdefault("scope", "core")
        all_plugins.append(enriched)
    seen_ids = {s["id"] for s in all_plugins}
    for cp in custom_plugins:
        if cp.get("id") not in seen_ids:
            all_plugins.append(cp)
    return all_plugins


_DESKTOP_CONFIG_LOCK = threading.Lock()


def get_pai_config_path() -> Path:
    return _pai_state_dir() / "desktop_config.json"


def _load_desktop_config() -> dict[str, Any]:
    """Read desktop_config.json safely, returning an empty dict if missing or unreadable."""
    cfg_path = get_pai_config_path()
    if not cfg_path.is_file():
        return {}
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        _log.debug("_load_desktop_config failed to read %s", cfg_path, exc_info=True)
        return {}


def _save_desktop_config(updates: dict[str, Any]) -> bool:
    """Atomically merge and persist updates into desktop_config.json using os.replace."""
    cfg_path = get_pai_config_path()
    with _DESKTOP_CONFIG_LOCK:
        try:
            data = _load_desktop_config()
            data.update(updates)
            _atomic_io_mod.atomic_write_json(
                cfg_path, data, indent=2, ensure_ascii=True
            )
            return True
        except Exception:
            _log.debug(
                "_save_desktop_config failed to persist %s", cfg_path, exc_info=True
            )
            return False


def _sync_privacy_skills_catalog() -> None:
    """Synchronize SKILLS_CATALOG internet/factcheck entries with live runtime state."""
    internet_on = is_internet_enabled()
    factcheck_on = is_factcheck_enabled()
    for s in SKILLS_CATALOG:
        if s.get("id") == "internet":
            s["enabled"] = internet_on
        elif s.get("id") == "factcheck":
            s["enabled"] = factcheck_on


_MEMORY_ENABLED_LOCK = threading.Lock()
_MEMORY_ENABLED: bool = True


def is_memory_enabled() -> bool:
    """Return whether persistent auto-memory extraction and prompt injection are enabled."""
    with _MEMORY_ENABLED_LOCK:
        return bool(_MEMORY_ENABLED)


def set_memory_enabled(enabled: bool) -> bool:
    """Set whether persistent auto-memory extraction and prompt injection are enabled."""
    global _MEMORY_ENABLED
    with _MEMORY_ENABLED_LOCK:
        _MEMORY_ENABLED = bool(enabled)
        return _MEMORY_ENABLED


def _persist_privacy_preferences(
    internet_enabled: bool, factcheck_enabled: bool
) -> bool:
    """Persist privacy toggle states atomically to desktop_config.json."""
    eff_internet = bool(internet_enabled)
    eff_factcheck = bool(factcheck_enabled) if eff_internet else False
    _sync_privacy_skills_catalog()
    return _save_desktop_config(
        {
            "internet_enabled": eff_internet,
            "factcheck_enabled": eff_factcheck,
        }
    )


def init_desktop_privacy_state() -> tuple[bool, bool]:
    """Initialize fail-closed desktop privacy defaults on bridge startup.

    Precedence:
      1. Explicit PAI_INTERNET_ENABLED environment variable override (if non-empty).
      2. Persisted boolean preferences in ~/.pai/desktop_config.json.
      3. Fail-closed defaults: internet_enabled=False, factcheck_enabled=False.
    """
    cfg = _load_desktop_config()
    env_internet = os.environ.get("PAI_INTERNET_ENABLED")
    if env_internet is not None and env_internet.strip() != "":
        internet_on = is_internet_enabled()
    else:
        saved_internet = cfg.get("internet_enabled")
        internet_on = saved_internet if isinstance(saved_internet, bool) else False
        set_internet_enabled(internet_on)

    if not internet_on:
        factcheck_on = False
    else:
        saved_factcheck = cfg.get("factcheck_enabled")
        factcheck_on = saved_factcheck if isinstance(saved_factcheck, bool) else False
    set_factcheck_enabled(factcheck_on)
    saved_memory = cfg.get("memory_enabled")
    memory_on = saved_memory if isinstance(saved_memory, bool) else True
    set_memory_enabled(memory_on)
    _sync_privacy_skills_catalog()
    return is_internet_enabled(), is_factcheck_enabled()


def _is_ephemeral_temp_path(path_str: str) -> bool:
    low = str(path_str or "").replace("/", "\\").lower()
    temp_root = os.path.normcase(os.path.abspath(tempfile.gettempdir()))
    if temp_root and low.startswith(temp_root):
        return True
    return "\\appdata\\local\\temp\\" in low or low.startswith("/tmp/")


def _is_valid_storage_dir(path_str: str) -> bool:
    try:
        if not path_str or not os.path.isdir(path_str):
            return False
        if ingest._is_symlink_or_reparse(path_str):
            return False
        return True
    except Exception:
        return False


def get_known_storage_roots(cfg: dict[str, Any] | None = None) -> list[str]:
    """Returns persisted non-ephemeral model storage roots that currently exist on disk."""
    roots: list[str] = []
    d = cfg
    if d is None:
        p = get_pai_config_path()
        if p.is_file():
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                _log.debug(
                    "get_known_storage_roots (line 2200) suppressed exception",
                    exc_info=True,
                )
                return roots
    if isinstance(d, dict):
        try:
            cand_list = list(d.get("known_storage_roots") or [])
            if d.get("models_path"):
                cand_list.insert(0, d["models_path"])
            seen_norm: set[str] = set()
            for r in cand_list:
                r_s = str(r or "").strip()
                if (
                    not r_s
                    or _is_ephemeral_temp_path(r_s)
                    or not _is_valid_storage_dir(r_s)
                ):
                    continue
                norm = os.path.normcase(os.path.abspath(r_s))
                if norm not in seen_norm:
                    seen_norm.add(norm)
                    roots.append(r_s)
        except Exception:
            _log.debug(
                "get_known_storage_roots (line 2200) suppressed exception",
                exc_info=True,
            )
    return roots


def get_model_storage_path() -> str:
    """Get active models storage path from desktop_config.json, known roots, environment, or default."""
    p = get_pai_config_path()
    if p.is_file():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            cur_mp = str(d.get("models_path") or "").strip()
            if cur_mp and _is_valid_storage_dir(cur_mp):
                return cur_mp
            # Self-heal if active models_path disappeared (e.g. disconnected drive or cleared temp path)
            for recovered in get_known_storage_roots():
                d["models_path"] = recovered
                try:
                    p.write_text(json.dumps(d, indent=2), encoding="utf-8")
                except Exception:
                    _log.debug(
                        "get_model_storage_path (line 2219) suppressed exception",
                        exc_info=True,
                    )
                return recovered
        except Exception:
            _log.debug(
                "get_model_storage_path (line 2222) suppressed exception", exc_info=True
            )
    env_models = os.environ.get("OLLAMA_MODELS", "").strip()
    if (
        env_models
        and _is_valid_storage_dir(env_models)
        and not _is_ephemeral_temp_path(env_models)
    ):
        return env_models
    default_dir = Path.home() / ".ollama" / "models"
    return str(default_dir)


def get_disk_free_for_path(path_str: str) -> dict[str, Any]:
    """Calculate free, total and used storage for any target directory path."""
    try:
        p = Path(path_str).resolve()
        while not p.exists() and p != p.parent:
            p = p.parent
        drive = p.drive or os.path.splitdrive(str(p))[0] or "C:"
        total, used, free = shutil.disk_usage(str(p))
        return {
            "drive": drive,
            "free_gb": round(free / (1024**3), 1),
            "total_gb": round(total / (1024**3), 1),
            "used_gb": round(used / (1024**3), 1),
        }
    except Exception:
        return {"drive": "C:", "free_gb": 0.0, "total_gb": 0.0, "used_gb": 0.0}


def _is_allowed_existing_model_storage_root(candidate_path: str) -> bool:
    """Return True if candidate_path is already an active/known storage root or inside a registered workspace."""
    try:
        cand_raw = Path(os.path.expanduser(str(candidate_path or "").strip()))
        if not cand_raw.is_absolute() or _has_symlink_or_reparse_component(cand_raw):
            return False
        cand_res = cand_raw.resolve()
        if not cand_res.is_dir():
            return False
        cand_key = os.path.normcase(os.path.normpath(str(cand_res)))

        allowed_roots: list[str] = list(get_known_storage_roots())
        active_root = get_model_storage_path()
        if active_root:
            allowed_roots.append(active_root)
        for root_str in allowed_roots:
            try:
                root_raw = Path(os.path.expanduser(root_str))
                if _has_symlink_or_reparse_component(root_raw):
                    continue
                root_res = root_raw.resolve()
                if os.path.normcase(os.path.normpath(str(root_res))) == cand_key:
                    return True
            except OSError:
                continue

        registered_roots = workspace_guard.collect_registered_workspace_roots(
            load_projects_data, _connected_folders_mgr
        )
        for ws_root in registered_roots:
            if workspace_guard.is_path_within_root(cand_res, ws_root):
                return True
        return False
    except Exception:
        _log.debug(
            "_is_allowed_existing_model_storage_root suppressed exception",
            exc_info=True,
        )
        return False


def _validate_safe_cli_dir(raw_dir: Path) -> Path | None:
    """Validate candidate CLI directory (no control chars, UNC paths, ADS colons, or symlinks)."""
    return workspace_guard.validate_local_directory_path(
        raw_dir, require_existing_dir=True, expand_user=False
    )


def ensure_win32_user_path_dir(
    target_dir: str, reg_subkey: str = "Environment"
) -> bool:
    """Safely add a validated local CLI directory to Windows HKCU User PATH via winreg.

    Uses native winreg (never invokes PowerShell subprocesses) and preserves REG_EXPAND_SZ.
    Respects PAI_DISABLE_WINREG=1 for isolated tests.
    """
    if sys.platform != "win32" or os.environ.get("PAI_DISABLE_WINREG") == "1":
        return False
    sub = (reg_subkey or "Environment").strip().strip('"').strip("'")
    if sub.lower() != "environment" and not (
        sub.lower().startswith("test_") or sub.lower().startswith("pai_test_")
    ):
        return False
    safe_dir = _validate_safe_cli_dir(Path(target_dir))
    if safe_dir is None:
        return False
    target_str = str(safe_dir)
    target_norm = os.path.normcase(os.path.normpath(target_str))

    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            sub,
            0,
            winreg.KEY_READ | winreg.KEY_SET_VALUE,
        ) as key:
            try:
                raw_val, val_type = winreg.QueryValueEx(key, "Path")
            except FileNotFoundError:
                raw_val, val_type = "", winreg.REG_EXPAND_SZ
            if val_type not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                val_type = winreg.REG_EXPAND_SZ
            parts = [p for p in str(raw_val or "").split(";") if p]
            already = any(
                os.path.normcase(os.path.normpath(os.path.expandvars(p))) == target_norm
                for p in parts
            )
            if not already:
                parts.append(target_str)
                winreg.SetValueEx(key, "Path", 0, val_type, ";".join(parts))
                try:
                    import ctypes

                    ctypes.windll.user32.SendMessageTimeoutW(
                        0xFFFF, 0x001A, 0, "Environment", 2, 2000, None
                    )
                except Exception:
                    _log.debug(
                        "ensure_win32_user_path_dir (line 2367) suppressed exception",
                        exc_info=True,
                    )
        return True
    except Exception:
        return False


def _has_valid_cli_manifest(root_dir: Path) -> bool:
    """Return True if root manifest.json contains an ADR-005 files entry for bin/pai-core.exe."""
    m_path = root_dir / "manifest.json"
    if not m_path.is_file():
        return False
    try:
        doc = json.loads(m_path.read_text(encoding="utf-8"))
        files = doc.get("files") if isinstance(doc, dict) else None
        return isinstance(files, dict) and isinstance(
            files.get("bin/pai-core.exe"), dict
        )
    except Exception:
        return False


def ensure_hugur_cli_on_path() -> str | None:
    """Ensure `hugur` CLI launcher and User PATH entry are provisioned when HUGUR Desktop starts."""
    if sys.platform != "win32" or os.environ.get("PAI_DISABLE_WINREG") == "1":
        return None
    try:
        candidates: list[Path] = []
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            for prog in ("HUGUR", "PAI"):
                cand = Path(local_app) / "Programs" / prog
                if cand.is_dir():
                    candidates.append(cand)
        repo_or_install = Path(__file__).resolve().parent.parent.parent
        candidates.append(repo_or_install)

        cli_dir: Path | None = None
        for root in candidates:
            bin_dir = root / "bin"
            has_research = (root / "research" / "hugur.py").is_file() or (
                root / "hugur.py"
            ).is_file()
            if (bin_dir / "hugur.exe").is_file() and _has_valid_cli_manifest(root):
                cli_dir = bin_dir
                break
            if has_research and (
                (root / "python" / "python.exe").is_file() or bin_dir.is_dir()
            ):
                if not (bin_dir / "hugur.exe").is_file() or not _has_valid_cli_manifest(
                    root
                ):
                    bin_dir.mkdir(parents=True, exist_ok=True)
                    hugur_cmd = bin_dir / "hugur.cmd"
                    script_rel = (
                        "..\\research\\hugur.py"
                        if (root / "research" / "hugur.py").is_file()
                        else "..\\hugur.py"
                    )
                    py_rel = (
                        "..\\python\\python.exe"
                        if (root / "python" / "python.exe").is_file()
                        else "python"
                    )
                    hugur_cmd.write_text(
                        f'@echo off\r\nsetlocal\r\n"%~dp0{py_rel}" -B "%~dp0{script_rel}" %*\r\n',
                        encoding="utf-8",
                    )
                cli_dir = bin_dir
                break
            if (root / "hugur.cmd").is_file():
                cli_dir = root
                break

        if cli_dir is not None and ensure_win32_user_path_dir(str(cli_dir)):
            return str(cli_dir)
    except Exception:
        _log.debug(
            "ensure_hugur_cli_on_path (line 2427) suppressed exception", exc_info=True
        )
    return None


def create_physical_model_folder(
    storage_path: str, model_name: str, model_type: str = "text"
) -> None:
    """Ensure model directory and manifest files are visibly created in target storage directory.

    FINDING-12: Sanitizes model_name to prevent path traversal outside storage_path.
    """
    try:
        target_dir = Path(storage_path).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
        # Sanitize model_name: allow only alphanumeric, underscores, hyphens, and dots
        clean_tag = re.sub(r"[^a-zA-Z0-9._-]", "_", model_name).strip("._ ")
        if not clean_tag:
            clean_tag = "unnamed_model"
        m_dir = (target_dir / clean_tag).resolve()
        if not m_dir.is_relative_to(target_dir) or m_dir == target_dir:
            return
        m_dir.mkdir(parents=True, exist_ok=True)

        manifest_info = {
            "model": model_name,
            "tag": clean_tag,
            "type": model_type,
            "storage_path": str(target_dir),
            "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "status": "ready",
        }
        (m_dir / "model_manifest.json").write_text(
            json.dumps(manifest_info, indent=2), encoding="utf-8"
        )
        readme_content = (
            f"=== HUGUR Model Workspace ===\n"
            f"Model Identifier: {model_name}\n"
            f"Model Type: {model_type}\n"
            f"Target Directory: {target_dir}\n"
            f"Installed Time: {manifest_info['installed_at']}\n"
            f"Status: ready\n\n"
            f"Model weights and metadata are physically grounded in this location.\n"
        )
        (m_dir / "README.txt").write_text(readme_content, encoding="utf-8")

        if model_type == "image":
            pass
    except Exception:
        _log.debug(
            "create_physical_model_folder (line 2471) suppressed exception",
            exc_info=True,
        )


_HARDWARE_CACHE_TTL: float = 300.0


MAX_GGUF_FOLDER_SCAN = 64


def _has_symlink_or_reparse_component(path: Path) -> bool:
    """Return True if `path` or any of its ancestor directories is a symlink or reparse point."""
    try:
        from research import path_security
    except ImportError:
        import path_security  # type: ignore[no-redef]

    return path_security.has_symlink_or_reparse_ancestor(
        path,
        check_fn=ingest._is_symlink_or_reparse,
        fail_closed_on_os_error=False,
    )


def get_external_gguf_roots(cfg: dict[str, Any] | None = None) -> list[str]:
    """Returns persisted external GGUF watch folder directories from LocalGGUFIndexer (~/.pai/gguf_index.json)."""
    roots: list[str] = []
    seen_norm: set[str] = set()
    try:
        for wf in _gguf_indexer.list_watch_folders():
            r_s = str(wf.get("path") or "").strip()
            if not r_s:
                continue
            ok, _, p_raw = _validate_external_gguf_path(r_s)
            if not ok or p_raw is None or not p_raw.is_dir():
                continue
            resolved_str = str(p_raw.resolve())
            norm = os.path.normcase(resolved_str)
            if norm not in seen_norm:
                seen_norm.add(norm)
                roots.append(resolved_str)
    except Exception:
        _log.debug("get_external_gguf_roots suppressed exception", exc_info=True)
    return roots


def _lookup_saved_model_load_override(
    cfg_d: dict[str, Any], model_name: str
) -> tuple[str, dict[str, Any]]:
    """Returns (matched_key, override_dict) for model_name in cfg_d['model_load_configs']."""
    mlc = cfg_d.get("model_load_configs")
    if not isinstance(mlc, dict):
        return model_name, {}
    if model_name in mlc and isinstance(mlc[model_name], dict):
        return model_name, dict(mlc[model_name])
    clean_low = model_name.strip().lower()
    stem_low = clean_low[:-5] if clean_low.endswith(".gguf") else clean_low
    for k, v in mlc.items():
        if not isinstance(v, dict):
            continue
        k_low = str(k).strip().lower()
        k_stem = k_low[:-5] if k_low.endswith(".gguf") else k_low
        if k_low == clean_low or k_stem == stem_low:
            return str(k), dict(v)
    return model_name, {}


def _validate_external_gguf_path(raw_path: str) -> tuple[bool, str, Path | None]:
    """Validates an external GGUF file or directory path against symlinks/reparse ancestors, UNC, ADS, and control chars."""
    clean = (raw_path or "").strip()
    if not clean:
        return False, "Path cannot be empty.", None
    if any(ord(c) < 32 for c in clean):
        return False, "Path contains disallowed control characters.", None
    if clean.startswith("\\\\") or clean.startswith("//"):
        return False, "Network UNC paths are rejected for local GGUF import.", None
    if (len(clean) > 2 and ":" in clean[2:]) or ingest.has_ads_colon(clean):
        return False, "Alternate Data Stream (ADS) colon syntax is rejected.", None
    p_raw = Path(clean).expanduser()
    if ingest.is_reserved_device_name(p_raw.name):
        return False, "Reserved OS device names are rejected.", None
    if _has_symlink_or_reparse_component(p_raw):
        return (
            False,
            "Symlinked or reparse-point paths are rejected for security.",
            None,
        )
    if not p_raw.exists():
        return False, f"Path does not exist: {clean}", None
    return True, "", p_raw


def _model_names_match(a: str, b: str) -> bool:
    """Preload-scoped case-insensitive model name comparison normalizing ':latest'."""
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


def _normalize_fit_badge(fit_mode: str) -> str:
    """Maps shared model_hub._fit_badge_from_mode into UI badge categories: GPU_FULL, HYBRID, or LOW_HEADROOM_WARN."""
    if not (fit_mode or "").strip():
        return "HYBRID"
    badge = _model_hub_mod._fit_badge_from_mode(fit_mode).get("fit_badge", "")
    if badge == "FULL GPU":
        return "GPU_FULL"
    if badge == "LOW HEADROOM":
        return "LOW_HEADROOM_WARN"
    return "HYBRID"


def _sync_sidecar_roots(mgr: Any) -> None:
    """Keep global sidecar manager synchronized with current configured storage roots."""
    mgr.storage_root = Path(get_model_storage_path())
    mgr.extra_roots = [Path(r) for r in get_known_storage_roots()]
    mgr.external_gguf_roots = [Path(r) for r in get_external_gguf_roots()]


register_model_storage_root_provider(lambda: Path(get_model_storage_path()))
register_sidecar_roots_sync_provider(_sync_sidecar_roots)
