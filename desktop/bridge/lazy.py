# ruff: noqa: E402, F401
"""Bridge lazy research/core proxies, loopback constants, and shared state."""

from __future__ import annotations

import os
import re
import secrets
import stat
import sys
import threading
import types
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .logging_store import (
    _SENSITIVE_DIAG_KEYS,
    _BridgeLoggingHandler,
    _BridgeLogStore,
    _infer_log_level_and_source,
    _log,
    redact_diagnostics_text,
    register_runtime_secret_provider,
    register_token_provider,
)

_bridge_log_store = _BridgeLogStore()
_BRIDGE_LOG_STORE = _bridge_log_store
_bridge_log_handler = _BridgeLoggingHandler(_bridge_log_store)
_log.addHandler(_bridge_log_handler)


def _safe_asdict(val: Any) -> Any:
    if val is None:
        return None
    try:
        if is_dataclass(val):
            return asdict(val)
    except Exception:
        _log.debug("_safe_asdict: dataclass conversion failed", exc_info=True)
    return None


# Add app directory, research directory and repository root to sys.path
_BRIDGE_SERVER_FILE: str | None = None
CURR_DIR = Path(__file__).resolve().parent.parent
RESEARCH_DIR = (
    CURR_DIR
    if (CURR_DIR / "agent_core.py").is_file()
    else (
        CURR_DIR / "research" if (CURR_DIR / "research").is_dir() else CURR_DIR.parent
    )
)
REPO_ROOT = CURR_DIR.parent

# Guard against None stdio when running under pythonw.exe on Windows
if sys.stdout is None:
    try:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    except OSError:
        pass
if sys.stderr is None:
    try:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    except OSError:
        pass


def append_log(msg: str, level: str | None = None, source: str | None = None) -> None:
    """Safe structured logger persisting to ring buffer, rotating file, and stderr."""
    resolved_level, resolved_source, clean_msg = _infer_log_level_and_source(
        msg, level=level, source=source
    )
    entry = _bridge_log_store.record(
        clean_msg, level=resolved_level, source=resolved_source
    )
    try:
        if sys.stderr is not None:
            sys.stderr.write(
                f"[{entry['ts_iso']}] [{entry['level']}] [{entry['source']}] {entry['message']}\n"
            )
            sys.stderr.flush()
    except (OSError, ValueError):
        pass


def _ensure_package_in_sys_modules(pkg_name: str, pkg_dir: Path) -> bool:
    """Register ``pkg_name`` in ``sys.modules`` from ``pkg_dir`` without mutating ``sys.path``."""
    import importlib.machinery
    import importlib.util

    if pkg_name in sys.modules:
        return True
    if not pkg_dir.is_dir():
        return False

    init_py = pkg_dir / "__init__.py"
    if init_py.is_file():
        spec = importlib.util.spec_from_file_location(
            pkg_name,
            init_py,
            submodule_search_locations=[str(pkg_dir)],
        )
        if spec is None or spec.loader is None:
            return False
        mod = importlib.util.module_from_spec(spec)
        sys.modules[pkg_name] = mod
        try:
            spec.loader.exec_module(mod)
        except Exception:
            sys.modules.pop(pkg_name, None)
            raise
        return True

    spec = importlib.machinery.ModuleSpec(pkg_name, None, is_package=True)
    spec.submodule_search_locations = [str(pkg_dir)]
    mod = importlib.util.module_from_spec(spec)
    sys.modules[pkg_name] = mod
    return True


def _load_module_from_file_candidates(
    module_name: str,
    candidate_dirs: tuple[Path, ...],
) -> Any:
    """Load a module from candidate directories via importlib.util and register in sys.modules."""
    import importlib.util

    existing = sys.modules.get(module_name)
    if existing is not None:
        return existing

    parts = module_name.split(".")
    for base_dir in candidate_dirs:
        py_candidate = base_dir.joinpath(*parts).with_suffix(".py")
        pkg_candidate = base_dir.joinpath(*parts, "__init__.py")
        if py_candidate.is_file():
            target = py_candidate
            sub_locs = None
        elif pkg_candidate.is_file():
            target = pkg_candidate
            sub_locs = [str(pkg_candidate.parent)]
        else:
            continue

        spec = importlib.util.spec_from_file_location(
            module_name,
            target,
            submodule_search_locations=sub_locs,
        )
        if spec is None or spec.loader is None:
            continue
        mod = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = mod
        try:
            spec.loader.exec_module(mod)
        except Exception:
            sys.modules.pop(module_name, None)
            raise
        return mod

    searched = ", ".join(str(d) for d in candidate_dirs)
    raise ImportError(
        f"No module named {module_name!r} (searched file locations: {searched})"
    )


def _import_research_module(module_name: str) -> Any:
    """Import ``research.<module_name>``, falling back to bare name and file-location loading."""
    import importlib

    try:
        return importlib.import_module(f"research.{module_name}")
    except ImportError:
        try:
            return importlib.import_module(module_name)
        except ImportError:
            # In a release slot where CURR_DIR/research or CURR_DIR/agent_core.py exists,
            # RESEARCH_DIR already points inside the active slot. In a repository layout,
            # RESEARCH_DIR is REPO_ROOT so also check RESEARCH_DIR / "research".
            if (CURR_DIR / "agent_core.py").is_file() or (
                CURR_DIR / "research"
            ).is_dir():
                research_pkg_dir = RESEARCH_DIR
                candidate_dirs: tuple[Path, ...] = (RESEARCH_DIR,)
            else:
                research_pkg_dir = (
                    RESEARCH_DIR / "research"
                    if (RESEARCH_DIR / "research").is_dir()
                    else RESEARCH_DIR
                )
                candidate_dirs = (RESEARCH_DIR / "research", RESEARCH_DIR)

            if _ensure_package_in_sys_modules("research", research_pkg_dir):
                try:
                    return importlib.import_module(f"research.{module_name}")
                except ImportError:
                    pass
            return _load_module_from_file_candidates(module_name, candidate_dirs)


def _import_desktop_module(module_name: str) -> Any:
    """Import ``desktop.<module_name>``, falling back to bare name and file-location loading."""
    import importlib

    try:
        return importlib.import_module(f"desktop.{module_name}")
    except ImportError:
        try:
            return importlib.import_module(module_name)
        except ImportError:
            if _ensure_package_in_sys_modules("desktop", CURR_DIR):
                try:
                    return importlib.import_module(f"desktop.{module_name}")
                except ImportError:
                    pass
            return _load_module_from_file_candidates(module_name, (CURR_DIR,))


_UNRESOLVED = object()


class _LazyModuleProxy:
    """Thread-safe lazy proxy for a module loaded via ``_import_research_module`` or a custom loader."""

    __slots__ = ("_mod_name", "_resolved", "_lock", "_loader")

    def __init__(self, module_name: str, loader: Any = None) -> None:
        object.__setattr__(self, "_mod_name", module_name)
        object.__setattr__(self, "_resolved", _UNRESOLVED)
        object.__setattr__(self, "_lock", threading.RLock())
        object.__setattr__(self, "_loader", loader or _import_research_module)

    def _peek_resolved(self) -> Any:
        mod = object.__getattribute__(self, "_resolved")
        return None if mod is _UNRESOLVED else mod

    def _lazy_resolve(self) -> Any:
        mod = object.__getattribute__(self, "_resolved")
        if mod is _UNRESOLVED:
            lock = object.__getattribute__(self, "_lock")
            with lock:
                mod = object.__getattribute__(self, "_resolved")
                if mod is _UNRESOLVED:
                    loader = object.__getattribute__(self, "_loader")
                    mod = loader(object.__getattribute__(self, "_mod_name"))
                    object.__setattr__(self, "_resolved", mod)
        return mod

    @property
    def __dict__(self) -> dict[str, Any]:
        return self._lazy_resolve().__dict__

    def __getattr__(self, name: str) -> Any:
        return getattr(self._lazy_resolve(), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._lazy_resolve(), name, value)

    def __delattr__(self, name: str) -> None:
        delattr(self._lazy_resolve(), name)

    def __dir__(self) -> list[str]:
        return dir(self._lazy_resolve())

    def __repr__(self) -> str:
        mod = object.__getattribute__(self, "_resolved")
        if mod is not _UNRESOLVED:
            return repr(mod)
        return f"<_LazyModuleProxy {object.__getattribute__(self, '_mod_name')!r} (unloaded)>"


class _LazySymbolProxy:
    """Thread-safe lazy proxy for a re-exported function, class, or constant on a lazy module."""

    __slots__ = ("_mod_proxy", "_attr_name", "_resolved", "_lock")

    def __init__(self, mod_proxy: _LazyModuleProxy, attr_name: str) -> None:
        object.__setattr__(self, "_mod_proxy", mod_proxy)
        object.__setattr__(self, "_attr_name", attr_name)
        object.__setattr__(self, "_resolved", _UNRESOLVED)
        object.__setattr__(self, "_lock", threading.RLock())

    def _lazy_resolve(self) -> Any:
        val = object.__getattribute__(self, "_resolved")
        if val is _UNRESOLVED:
            lock = object.__getattribute__(self, "_lock")
            with lock:
                val = object.__getattribute__(self, "_resolved")
                if val is _UNRESOLVED:
                    mod = object.__getattribute__(self, "_mod_proxy")._lazy_resolve()
                    val = getattr(mod, object.__getattribute__(self, "_attr_name"))
                    object.__setattr__(self, "_resolved", val)
        return val

    @property
    def __dict__(self) -> dict[str, Any]:
        return self._lazy_resolve().__dict__

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._lazy_resolve()(*args, **kwargs)

    def __instancecheck__(self, instance: Any) -> bool:
        return isinstance(instance, self._lazy_resolve())

    def __subclasscheck__(self, subclass: Any) -> bool:
        return issubclass(subclass, self._lazy_resolve())

    def __getattr__(self, name: str) -> Any:
        return getattr(self._lazy_resolve(), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._lazy_resolve(), name, value)

    def __delattr__(self, name: str) -> None:
        delattr(self._lazy_resolve(), name)

    def __dir__(self) -> list[str]:
        return dir(self._lazy_resolve())

    def __getitem__(self, key: Any) -> Any:
        return self._lazy_resolve()[key]

    def __setitem__(self, key: Any, value: Any) -> None:
        self._lazy_resolve()[key] = value

    def __delitem__(self, key: Any) -> None:
        del self._lazy_resolve()[key]

    def __iter__(self) -> Any:
        return iter(self._lazy_resolve())

    def __len__(self) -> int:
        return len(self._lazy_resolve())

    def __contains__(self, item: Any) -> bool:
        return item in self._lazy_resolve()

    def __bool__(self) -> bool:
        return bool(self._lazy_resolve())

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, _LazySymbolProxy):
            other = other._lazy_resolve()
        return self._lazy_resolve() == other

    def __ne__(self, other: Any) -> bool:
        return not self.__eq__(other)

    def __hash__(self) -> int:
        return hash(self._lazy_resolve())

    def __str__(self) -> str:
        return str(self._lazy_resolve())

    def __add__(self, other: Any) -> Any:
        return self._lazy_resolve() + other

    def __radd__(self, other: Any) -> Any:
        return other + self._lazy_resolve()

    def __int__(self) -> int:
        return int(self._lazy_resolve())

    def __lt__(self, other: Any) -> bool:
        if isinstance(other, _LazySymbolProxy):
            other = other._lazy_resolve()
        return self._lazy_resolve() < other

    def __le__(self, other: Any) -> bool:
        if isinstance(other, _LazySymbolProxy):
            other = other._lazy_resolve()
        return self._lazy_resolve() <= other

    def __gt__(self, other: Any) -> bool:
        if isinstance(other, _LazySymbolProxy):
            other = other._lazy_resolve()
        return self._lazy_resolve() > other

    def __ge__(self, other: Any) -> bool:
        if isinstance(other, _LazySymbolProxy):
            other = other._lazy_resolve()
        return self._lazy_resolve() >= other

    def __repr__(self) -> str:
        val = object.__getattribute__(self, "_resolved")
        if val is not _UNRESOLVED:
            return repr(val)
        mod_name = object.__getattribute__(
            object.__getattribute__(self, "_mod_proxy"), "_mod_name"
        )
        attr_name = object.__getattribute__(self, "_attr_name")
        return f"<_LazySymbolProxy {mod_name}.{attr_name} (unloaded)>"


class _LazySingletonProxy:
    """Thread-safe lazy proxy for a module-level singleton constructed on first access."""

    __slots__ = ("_factory", "_resolved", "_lock")

    def __init__(self, factory: Any) -> None:
        object.__setattr__(self, "_factory", factory)
        object.__setattr__(self, "_resolved", _UNRESOLVED)
        object.__setattr__(self, "_lock", threading.RLock())

    def _peek_resolved(self) -> Any:
        obj = object.__getattribute__(self, "_resolved")
        return None if obj is _UNRESOLVED else obj

    def _lazy_resolve(self) -> Any:
        obj = object.__getattribute__(self, "_resolved")
        if obj is _UNRESOLVED:
            lock = object.__getattribute__(self, "_lock")
            with lock:
                obj = object.__getattribute__(self, "_resolved")
                if obj is _UNRESOLVED:
                    obj = object.__getattribute__(self, "_factory")()
                    object.__setattr__(self, "_resolved", obj)
        return obj

    @property
    def __dict__(self) -> dict[str, Any]:
        return self._lazy_resolve().__dict__

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._lazy_resolve()(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._lazy_resolve(), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._lazy_resolve(), name, value)

    def __delattr__(self, name: str) -> None:
        delattr(self._lazy_resolve(), name)

    def __dir__(self) -> list[str]:
        return dir(self._lazy_resolve())

    def __iter__(self) -> Any:
        return iter(self._lazy_resolve())

    def __len__(self) -> int:
        return len(self._lazy_resolve())

    def __getitem__(self, key: Any) -> Any:
        return self._lazy_resolve()[key]

    def __contains__(self, item: Any) -> bool:
        return item in self._lazy_resolve()

    def __bool__(self) -> bool:
        return bool(self._lazy_resolve())

    def __repr__(self) -> str:
        obj = object.__getattribute__(self, "_resolved")
        if obj is not _UNRESOLVED:
            return repr(obj)
        return "<_LazySingletonProxy (uninitialized)>"


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (_LazySymbolProxy, _LazySingletonProxy)):
        return obj._lazy_resolve()
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def asdict(obj: Any, **kwargs: Any) -> Any:
    import dataclasses

    return dataclasses.asdict(obj, **kwargs)


def is_dataclass(obj: Any) -> bool:
    import dataclasses

    return dataclasses.is_dataclass(obj)


def _create_thread_pool(max_workers: int, thread_name_prefix: str) -> Any:
    import concurrent.futures

    return concurrent.futures.ThreadPoolExecutor(
        max_workers=max_workers, thread_name_prefix=thread_name_prefix
    )


workspace_guard = _LazyModuleProxy("workspace_guard", loader=_import_desktop_module)
_atomic_io_mod = _LazyModuleProxy("atomic_io")
_subprocess_win32_mod = _LazyModuleProxy("subprocess_win32")
no_window_kwargs = _LazySymbolProxy(_subprocess_win32_mod, "no_window_kwargs")
_cloud_ai_mod = _LazyModuleProxy("cloud_ai")
_service_manager_mod = _LazyModuleProxy("service_manager")
OLLAMA_LOOPBACK_ENDPOINT = _LazySymbolProxy(
    _service_manager_mod, "OLLAMA_LOOPBACK_ENDPOINT"
)
fetch_ollama_tags = _LazySymbolProxy(_service_manager_mod, "fetch_ollama_tags")
probe_ollama_endpoint = _LazySymbolProxy(_service_manager_mod, "probe_ollama_endpoint")
CLOUD_PROVIDERS = _LazySymbolProxy(_cloud_ai_mod, "CLOUD_PROVIDERS")
VIRTUAL_MODELS = _LazySymbolProxy(_cloud_ai_mod, "VIRTUAL_MODELS")
add_configured_model = _LazySymbolProxy(_cloud_ai_mod, "add_configured_model")
add_provider_key = _LazySymbolProxy(_cloud_ai_mod, "add_provider_key")
discover_provider_models = _LazySymbolProxy(_cloud_ai_mod, "discover_provider_models")
generate_image_cloud = _LazySymbolProxy(_cloud_ai_mod, "generate_image_cloud")
get_active_cloud_model = _LazySymbolProxy(_cloud_ai_mod, "get_active_cloud_model")
get_active_cloud_provider = _LazySymbolProxy(_cloud_ai_mod, "get_active_cloud_provider")
get_allowed_loopback_ports = _LazySymbolProxy(
    _cloud_ai_mod, "get_allowed_loopback_ports"
)
get_configured_models = _LazySymbolProxy(_cloud_ai_mod, "get_configured_models")
get_provider_key = _LazySymbolProxy(_cloud_ai_mod, "get_provider_key")
get_provider_keys = _LazySymbolProxy(_cloud_ai_mod, "get_provider_keys")
get_trusted_loopback_ports = _LazySymbolProxy(
    _cloud_ai_mod, "get_trusted_loopback_ports"
)
has_usable_cloud_keys = _LazySymbolProxy(_cloud_ai_mod, "has_usable_cloud_keys")
is_cloud_model = _LazySymbolProxy(_cloud_ai_mod, "is_cloud_model")
is_forbidden_loopback_port = _LazySymbolProxy(
    _cloud_ai_mod, "is_forbidden_loopback_port"
)
list_available_cloud_models = _LazySymbolProxy(
    _cloud_ai_mod, "list_available_cloud_models"
)
load_cloud_config = _LazySymbolProxy(_cloud_ai_mod, "load_cloud_config")
query_cloud_ai = _LazySymbolProxy(_cloud_ai_mod, "query_cloud_ai")
remove_configured_model = _LazySymbolProxy(_cloud_ai_mod, "remove_configured_model")
remove_provider_key = _LazySymbolProxy(_cloud_ai_mod, "remove_provider_key")
resolve_local_virtual_model = _LazySymbolProxy(
    _cloud_ai_mod, "resolve_local_virtual_model"
)
run_model_fusion = _LazySymbolProxy(_cloud_ai_mod, "run_model_fusion")
_sanitize_response_format = _LazySymbolProxy(_cloud_ai_mod, "sanitize_response_format")
set_active_cloud_model = _LazySymbolProxy(_cloud_ai_mod, "set_active_cloud_model")
set_custom_endpoint = _LazySymbolProxy(_cloud_ai_mod, "set_custom_endpoint")
set_provider_key = _LazySymbolProxy(_cloud_ai_mod, "set_provider_key")
test_provider_connection = _LazySymbolProxy(_cloud_ai_mod, "test_provider_connection")

_fact_checker_mod = _LazyModuleProxy("fact_checker")
FactualClaim = _LazySymbolProxy(_fact_checker_mod, "FactualClaim")
calculate_information_trust_score = _LazySymbolProxy(
    _fact_checker_mod, "calculate_information_trust_score"
)
format_factcheck_report = _LazySymbolProxy(_fact_checker_mod, "format_factcheck_report")
is_factcheck_enabled = _LazySymbolProxy(_fact_checker_mod, "is_factcheck_enabled")
set_factcheck_enabled = _LazySymbolProxy(_fact_checker_mod, "set_factcheck_enabled")
verify_text_claims = _LazySymbolProxy(_fact_checker_mod, "verify_text_claims")

_internet_service_mod = _LazyModuleProxy("internet_service")
fetch_live_weather = _LazySymbolProxy(_internet_service_mod, "fetch_live_weather")
fetch_url_text = _LazySymbolProxy(_internet_service_mod, "fetch_url_text")
filter_relevant_citations = _LazySymbolProxy(
    _internet_service_mod, "filter_relevant_citations"
)
get_live_grounding_context = _LazySymbolProxy(
    _internet_service_mod, "get_live_grounding_context"
)
is_internet_enabled = _LazySymbolProxy(_internet_service_mod, "is_internet_enabled")
search_web = _LazySymbolProxy(_internet_service_mod, "search_web")
set_internet_enabled = _LazySymbolProxy(_internet_service_mod, "set_internet_enabled")

_search_providers_mod = _LazyModuleProxy("search_providers")
get_public_search_config = _LazySymbolProxy(
    _search_providers_mod, "get_public_search_config"
)
list_search_providers = _LazySymbolProxy(_search_providers_mod, "list_search_providers")
save_web_search_config = _LazySymbolProxy(
    _search_providers_mod, "save_web_search_config"
)
test_search_provider = _LazySymbolProxy(_search_providers_mod, "test_search_provider")

_humanizer_engine_mod = _LazyModuleProxy("humanizer_engine")
AIDetector = _LazySymbolProxy(_humanizer_engine_mod, "AIDetector")
GrammarChecker = _LazySymbolProxy(_humanizer_engine_mod, "GrammarChecker")
OllamaLogprobScorer = _LazySymbolProxy(_humanizer_engine_mod, "OllamaLogprobScorer")
PlagiarismChecker = _LazySymbolProxy(_humanizer_engine_mod, "PlagiarismChecker")
TextHumanizer = _LazySymbolProxy(_humanizer_engine_mod, "TextHumanizer")

_thinking_engine_mod = _LazyModuleProxy("thinking_engine")
assess_temporal_stability = _LazySymbolProxy(
    _thinking_engine_mod, "assess_temporal_stability"
)
classify_context_mode = _LazySymbolProxy(_thinking_engine_mod, "classify_context_mode")
compute_adaptive_context_budget = _LazySymbolProxy(
    _thinking_engine_mod, "compute_adaptive_context_budget"
)
detect_puzzle_or_constraints = _LazySymbolProxy(
    _thinking_engine_mod, "detect_puzzle_or_constraints"
)
enforce_commonmark_compliance = _LazySymbolProxy(
    _thinking_engine_mod, "enforce_commonmark_compliance"
)
extract_interactive_question = _LazySymbolProxy(
    _thinking_engine_mod, "extract_interactive_question"
)
extract_structured_verdict = _LazySymbolProxy(
    _thinking_engine_mod, "extract_structured_verdict"
)
format_cognitive_system_prompt = _LazySymbolProxy(
    _thinking_engine_mod, "format_cognitive_system_prompt"
)
format_role_cognitive_prompt = _LazySymbolProxy(
    _thinking_engine_mod, "format_role_cognitive_prompt"
)
parse_thinking_response = _LazySymbolProxy(
    _thinking_engine_mod, "parse_thinking_response"
)
evaluate_clarification_vs_assumption = _LazySymbolProxy(
    _thinking_engine_mod, "evaluate_clarification_vs_assumption"
)
quarantine_untrusted_input = _LazySymbolProxy(
    _thinking_engine_mod, "quarantine_untrusted_input"
)
resolve_conversational_coreference = _LazySymbolProxy(
    _thinking_engine_mod, "resolve_conversational_coreference"
)
score_query_complexity = _LazySymbolProxy(
    _thinking_engine_mod, "score_query_complexity"
)

platform_ops: Any = _LazyModuleProxy("platform_ops", loader=_import_desktop_module)

_attachment_vault_mod = _LazyModuleProxy(
    "attachment_vault", loader=_import_desktop_module
)
_VAULT_IMAGE_EXTENSIONS: Any = _LazySymbolProxy(
    _attachment_vault_mod, "IMAGE_EXTENSIONS"
)
_VAULT_SAFE_THUMBNAIL_MIMES: Any = _LazySymbolProxy(
    _attachment_vault_mod, "SAFE_THUMBNAIL_MIME_TYPES"
)
get_attachment_vault: Any = _LazySymbolProxy(
    _attachment_vault_mod, "get_attachment_vault"
)
sanitize_session_id: Any = _LazySymbolProxy(
    _attachment_vault_mod, "sanitize_session_id"
)
_vault_estimate_tokens: Any = _LazySymbolProxy(_attachment_vault_mod, "estimate_tokens")
_vault_parse_document_full: Any = _LazySymbolProxy(
    _attachment_vault_mod, "parse_document_full"
)
_vault_verify_mime: Any = _LazySymbolProxy(
    _attachment_vault_mod, "verify_mime_and_magic"
)

ephemeral_policy = _LazyModuleProxy("ephemeral_policy")

_auto_memory_mod = _LazyModuleProxy("auto_memory")
AutoMemoryManager = _LazySymbolProxy(_auto_memory_mod, "AutoMemoryManager")
detect_implicit_preferences = _LazySymbolProxy(
    _auto_memory_mod, "detect_implicit_preferences"
)
detect_memory_intent = _LazySymbolProxy(_auto_memory_mod, "detect_memory_intent")

_local_rag_mod = _LazyModuleProxy("local_rag")
LocalRAGStore = _LazySymbolProxy(_local_rag_mod, "LocalRAGStore")
DEFAULT_RAG_CHAR_BUDGET = _LazySymbolProxy(_local_rag_mod, "DEFAULT_RAG_CHAR_BUDGET")
sanitize_and_envelope_passages = _LazySymbolProxy(
    _local_rag_mod, "sanitize_and_envelope_passages"
)

_stylometry_mod = _LazyModuleProxy("stylometry")
StylometryAnalyzer = _LazySymbolProxy(_stylometry_mod, "StylometryAnalyzer")

_cowork_mod = _LazyModuleProxy("cowork")
ConnectedFoldersManager = _LazySymbolProxy(_cowork_mod, "ConnectedFoldersManager")
CoworkOrchestrator = _LazySymbolProxy(_cowork_mod, "CoworkOrchestrator")
StuckDetectorWatchdog = _LazySymbolProxy(_cowork_mod, "StuckDetectorWatchdog")

_council_mod = _LazyModuleProxy("council")
ModelCouncilRunner = _LazySymbolProxy(_council_mod, "ModelCouncilRunner")

_thought_graph_mod = _LazyModuleProxy("thought_graph")
SubconsciousBlackboard = _LazySymbolProxy(_thought_graph_mod, "SubconsciousBlackboard")
ThoughtGraph = _LazySymbolProxy(_thought_graph_mod, "ThoughtGraph")

_crash_reasoning_mcp_mod = _LazyModuleProxy("crash_reasoning_mcp")
CRASHTracker = _LazySymbolProxy(_crash_reasoning_mcp_mod, "CRASHTracker")

_reasoning_engine_mod = _LazyModuleProxy("reasoning_engine")
RadialExplorer = _LazySymbolProxy(_reasoning_engine_mod, "RadialExplorer")
ThinkToolsPipeline = _LazySymbolProxy(_reasoning_engine_mod, "ThinkToolsPipeline")
TreeOfThoughtsEngine = _LazySymbolProxy(_reasoning_engine_mod, "TreeOfThoughtsEngine")

_hardware_telemetry_mod = _LazyModuleProxy("hardware_telemetry")
HardwareTelemetry = _LazySymbolProxy(_hardware_telemetry_mod, "HardwareTelemetry")

_automation_mod = _LazyModuleProxy("automation")
parse_automation_intent = _LazySymbolProxy(_automation_mod, "parse_automation_intent")
execute_automation_task = _LazySymbolProxy(_automation_mod, "execute_automation_task")
parse_telegram_intent = _LazySymbolProxy(_automation_mod, "parse_telegram_intent")
parse_whatsapp_intent = _LazySymbolProxy(_automation_mod, "parse_whatsapp_intent")

_desktop_control_mod = _LazyModuleProxy("desktop_control")
DesktopController = _LazySymbolProxy(_desktop_control_mod, "DesktopController")
find_ui_agent_binary = _LazySymbolProxy(_desktop_control_mod, "find_ui_agent_binary")

_desktop_orchestrator_mod = _LazyModuleProxy("desktop_orchestrator")
DesktopOrchestrator = _LazySymbolProxy(_desktop_orchestrator_mod, "DesktopOrchestrator")

ingest = _LazyModuleProxy("ingest")
mcp_client = _LazyModuleProxy("mcp_client")
net_guard = _LazyModuleProxy("net_guard")


def _open_ollama_loopback(req: urllib.request.Request, timeout: float = 15.0) -> Any:
    """Open a local Ollama loopback request via net_guard with proxy bypass, port 11434 pinning, and no redirects."""
    return net_guard.guarded_urlopen(
        req,
        timeout=timeout,
        allow_loopback=True,
        allow_redirects=False,
        allowed_loopback_ports=(11434,),
    )


_mcp_hub_mod = _LazyModuleProxy("mcp_hub")
MCPHubManager = _LazySymbolProxy(_mcp_hub_mod, "MCPHubManager")
MCPVaultManager = _LazySymbolProxy(_mcp_hub_mod, "MCPVaultManager")

_plugin_manager_mod = _LazyModuleProxy("plugin_manager")
PluginBundleManager = _LazySymbolProxy(_plugin_manager_mod, "PluginBundleManager")
PluginScanner = _LazySymbolProxy(_plugin_manager_mod, "PluginScanner")
load_ecc_commands_catalog = _LazySymbolProxy(
    _plugin_manager_mod, "load_ecc_commands_catalog"
)
load_ecc_skills_catalog = _LazySymbolProxy(
    _plugin_manager_mod, "load_ecc_skills_catalog"
)
resolve_ecc_slash_command = _LazySymbolProxy(
    _plugin_manager_mod, "resolve_ecc_slash_command"
)
resolve_skill_slash_command = _LazySymbolProxy(
    _plugin_manager_mod, "resolve_skill_slash_command"
)
sanitize_skill_slug = _LazySymbolProxy(_plugin_manager_mod, "sanitize_skill_slug")

finetune_studio = _LazyModuleProxy("finetune_studio")
github_tools = _LazyModuleProxy("github_tools")
pc_diagnostics = _LazyModuleProxy("pc_diagnostics")
prompt_optimizer = _LazyModuleProxy("prompt_optimizer")
terminal_executor = _LazyModuleProxy("terminal_executor")

_skill_learner_mod = _LazyModuleProxy("skill_learner")
AGENCY_SPECIALIST_SKILLS = _LazySymbolProxy(
    _skill_learner_mod, "AGENCY_SPECIALIST_SKILLS"
)
NEXUS_RUNBOOKS = _LazySymbolProxy(_skill_learner_mod, "NEXUS_RUNBOOKS")
SkillDistiller = _LazySymbolProxy(_skill_learner_mod, "SkillDistiller")
assess_workflow_worthiness = _LazySymbolProxy(
    _skill_learner_mod, "assess_workflow_worthiness"
)
classify_nexus_runbook = _LazySymbolProxy(_skill_learner_mod, "classify_nexus_runbook")

_agency_registry_mod = _LazyModuleProxy("agency_registry")
activate_agent_as_skill = _LazySymbolProxy(
    _agency_registry_mod, "activate_agent_as_skill"
)
get_agency_agent = _LazySymbolProxy(_agency_registry_mod, "get_agency_agent")
list_agency_divisions = _LazySymbolProxy(_agency_registry_mod, "list_agency_divisions")
load_agency_catalog = _LazySymbolProxy(_agency_registry_mod, "load_agency_catalog")
resolve_agent_mentions = _LazySymbolProxy(
    _agency_registry_mod, "resolve_agent_mentions"
)
search_agency_agents = _LazySymbolProxy(_agency_registry_mod, "search_agency_agents")

_context_engine_mod = _LazyModuleProxy("context_engine")
AgentToolLoop = _LazySymbolProxy(_context_engine_mod, "AgentToolLoop")
ContextWindowAssembler = _LazySymbolProxy(_context_engine_mod, "ContextWindowAssembler")
iterative_retrieve_workspace_context = _LazySymbolProxy(
    _context_engine_mod, "iterative_retrieve_workspace_context"
)

_local_sidecars_mod = _LazyModuleProxy("local_sidecars")
BONSAI_MODEL_CATALOG = _LazySymbolProxy(_local_sidecars_mod, "BONSAI_MODEL_CATALOG")
FREE_CLOUD_IMAGE_CATALOG = _LazySymbolProxy(
    _local_sidecars_mod, "FREE_CLOUD_IMAGE_CATALOG"
)
LOCAL_IMAGE_MODEL_CATALOG = _LazySymbolProxy(
    _local_sidecars_mod, "LOCAL_IMAGE_MODEL_CATALOG"
)
SidecarRuntimeManager: Any = _LazySymbolProxy(
    _local_sidecars_mod, "SidecarRuntimeManager"
)
assess_install_and_run_readiness = _LazySymbolProxy(
    _local_sidecars_mod, "assess_install_and_run_readiness"
)
assess_model_hardware_fit = _LazySymbolProxy(
    _local_sidecars_mod, "assess_model_hardware_fit"
)
probe_hardware_fit_inputs = _LazySymbolProxy(
    _local_sidecars_mod, "probe_hardware_fit_inputs"
)
check_runtime_admission = _LazySymbolProxy(
    _local_sidecars_mod, "check_runtime_admission"
)
find_llama_server_binary = _LazySymbolProxy(
    _local_sidecars_mod, "find_llama_server_binary"
)
find_sd_cpp_binary = _LazySymbolProxy(_local_sidecars_mod, "find_sd_cpp_binary")
get_gguf_models_dir = _LazySymbolProxy(_local_sidecars_mod, "get_gguf_models_dir")
get_image_models_dir = _LazySymbolProxy(_local_sidecars_mod, "get_image_models_dir")
get_model_spec = _LazySymbolProxy(_local_sidecars_mod, "get_model_spec")
parse_gguf_quantization = _LazySymbolProxy(
    _local_sidecars_mod, "parse_gguf_quantization"
)
_iter_safe_gguf_files = _LazySymbolProxy(_local_sidecars_mod, "_iter_safe_gguf_files")
_walk_safe_gguf_files = _LazySymbolProxy(_local_sidecars_mod, "_walk_safe_gguf_files")

_sidecar_installer_mod = _LazyModuleProxy("sidecar_installer")
provision_runtime_and_model = _LazySymbolProxy(
    _sidecar_installer_mod, "provision_runtime_and_model"
)
memory_optimizer = _LazyModuleProxy("memory_optimizer")
_model_hub_mod = _LazyModuleProxy("model_hub")

_office_control_plane_mod = _LazyModuleProxy("office_control_plane")
BudgetPolicy = _LazySymbolProxy(_office_control_plane_mod, "BudgetPolicy")
OfficeControlPlane = _LazySymbolProxy(_office_control_plane_mod, "OfficeControlPlane")
TicketBoard = _LazySymbolProxy(_office_control_plane_mod, "TicketBoard")

_conversation_dag_mod = _LazyModuleProxy("conversation_dag")
ConversationDAG: Any = _LazySymbolProxy(_conversation_dag_mod, "ConversationDAG")
extract_distilled_conclusion = _LazySymbolProxy(
    _conversation_dag_mod, "extract_distilled_conclusion"
)
_DAG_UNSET = object()

_topic_router_mod = _LazyModuleProxy("topic_router")
SemanticTopicRouter: Any = _LazySymbolProxy(_topic_router_mod, "SemanticTopicRouter")
TopicRoutingDecision: Any = _LazySymbolProxy(_topic_router_mod, "TopicRoutingDecision")
should_attach_workspace = _LazySymbolProxy(_topic_router_mod, "should_attach_workspace")

_graph_bridge_mod = _LazyModuleProxy("graph_bridge")
WorkspaceGraphBridge: Any = _LazySymbolProxy(_graph_bridge_mod, "WorkspaceGraphBridge")
_memory_reflector_mod = _LazyModuleProxy("memory_reflector")
ReflectionStore = _LazySymbolProxy(_memory_reflector_mod, "ReflectionStore")
_mcp_apps_host_mod = _LazyModuleProxy("mcp_apps_host")
McpAppsHostManager = _LazySymbolProxy(_mcp_apps_host_mod, "McpAppsHostManager")

_config_mod = _LazyModuleProxy("config")
get_user_config_path = _LazySymbolProxy(_config_mod, "get_user_config_path")
load_user_config = _LazySymbolProxy(_config_mod, "load_user_config")
save_user_config = _LazySymbolProxy(_config_mod, "save_user_config")

agent_trace_otel = _LazyModuleProxy("agent_trace_otel")
ast_chassis_verifier = _LazyModuleProxy("ast_chassis_verifier")
hardware_deep_probe = _LazyModuleProxy("hardware_deep_probe")
model_resource_manager = _LazyModuleProxy("model_resource_manager")
_hardware_deep_probe_mod = hardware_deep_probe
_model_resource_manager_mod = model_resource_manager
inspect_gguf_metadata = _LazySymbolProxy(
    _model_resource_manager_mod, "inspect_gguf_metadata"
)
openui_catalog = _LazyModuleProxy("openui_catalog")
openui_tools = _LazyModuleProxy("openui_tools")
replay_simulator = _LazyModuleProxy("replay_simulator")
trajectory_evals = _LazyModuleProxy("trajectory_evals")
webapp_verifier = _LazyModuleProxy("webapp_verifier")

# Desktop PC Control Governance & HITL Pending Actions
_desktop_abort_event = threading.Event()
_pending_hitl_actions: dict[str, dict[str, Any]] = {}
_resolved_hitl_actions: dict[str, dict[str, Any]] = {}
_MAX_RESOLVED_HITL_ACTIONS = 100
_pending_hitl_lock = threading.Lock()
_LOCAL_VISION_HINTS = (
    "llava",
    "qwen2.5vl",
    "qwen3-vl",
    "moondream",
    "minicpm-v",
    "llama3.2-vision",
    "bakllava",
    "gemma3",
    "vision",
)


HOST = "127.0.0.1"

# --- FINDING-01: Per-launch bridge token for all /api/* routes ---
PAI_BRIDGE_TOKEN: str = (
    os.environ.get("HUGUR_BRIDGE_TOKEN")
    or os.environ.get("PAI_BRIDGE_TOKEN", "")
    or secrets.token_urlsafe(32)
)
HUGUR_BRIDGE_TOKEN: str = PAI_BRIDGE_TOKEN
_MAX_REQUEST_BODY = 16 * 1024 * 1024  # 16 MiB (FINDING-12)
_MAX_SESSION_IMPORT_BODY = (
    32 * 1024 * 1024
)  # 32 MiB JSON body for /api/sessions/import (chat backup / archive import)
_MAX_PARSE_FILE_BODY = (
    72 * 1024 * 1024
)  # 72 MiB JSON body for /api/chat/parse_file (50 MiB raw file base64-encoded)
_MAX_DECOMPRESSED_ARCHIVE_BYTES = (
    10 * 1024 * 1024
)  # 10 MiB limit for zip/docx/xlsx (FINDING-12)

_DIAG_BEARER_RE = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]{6,}")
_DIAG_AUTH_HEADER_RE = re.compile(
    r"(?i)\b(X-PAI-Token|X-HUGUR-Token|Authorization)\s*[:=]\s*[^\s,;\"']+"
)
_DIAG_SECRET_PREFIX_RE = re.compile(
    r"\b(?:sk-proj-[A-Za-z0-9_-]{10,}|sk-ant-[A-Za-z0-9_-]{10,}|sk-[A-Za-z0-9_-]{12,}|"
    r"gsk_[A-Za-z0-9_-]{12,}|xai-[A-Za-z0-9_-]{12,}|AIza[0-9A-Za-z_-]{20,}|"
    r"ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"hf_[A-Za-z0-9]{16,}|AKIA[0-9A-Z]{16})\b"
)
_DIAG_KV_SECRET_RE = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|bridge[_-]?token|secret[_-]?key|client[_-]?secret|password|passwd|private[_-]?key)\s*([:=])\s*['\"]?[^\s,;'\"}{\]]{4,}['\"]?"
)
_DIAG_GENERIC_HOME_RE = re.compile(
    r"(?i)(?:[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s\"']+|/Users/[^/\s\"']+|/home/[^/\s\"']+)"
)
_DIAG_SENSITIVE_KEYS = _SENSITIVE_DIAG_KEYS | frozenset({"auth_token"})


def _redact_bridge_tokens(text: str) -> str:
    out = str(text or "")
    candidates = {
        PAI_BRIDGE_TOKEN,
        HUGUR_BRIDGE_TOKEN,
        os.environ.get("PAI_BRIDGE_TOKEN", ""),
        os.environ.get("HUGUR_BRIDGE_TOKEN", ""),
    }
    for tok in candidates:
        if tok and len(tok) >= 6 and tok in out:
            out = out.replace(tok, "[REDACTED_TOKEN]")
    return out


def _redact_home_paths(text: str) -> str:
    out = str(text or "")
    try:
        home_str = str(Path.home())
        if home_str and len(home_str) > 1:
            variants = {
                home_str,
                home_str.replace("\\", "/"),
                home_str.replace("/", "\\"),
            }
            for v in sorted(variants, key=len, reverse=True):
                if v and v in out:
                    out = out.replace(v, "~")
    except Exception:
        _log.debug("_redact_home_paths: Path.home() resolution failed", exc_info=True)
    out = _DIAG_GENERIC_HOME_RE.sub("~", out)
    return out


def _redact_diagnostics_text(text: str, extra_secrets: list[str] | None = None) -> str:
    out = _redact_bridge_tokens(str(text or ""))
    if extra_secrets:
        for secret_val in sorted(
            {s for s in extra_secrets if isinstance(s, str) and len(s) >= 6},
            key=len,
            reverse=True,
        ):
            out = out.replace(secret_val, "[REDACTED_TOKEN]")
    out = _DIAG_BEARER_RE.sub(r"\1[REDACTED_TOKEN]", out)
    out = _DIAG_AUTH_HEADER_RE.sub(r"\1: [REDACTED_TOKEN]", out)
    out = _DIAG_SECRET_PREFIX_RE.sub("[REDACTED_SECRET]", out)
    out = _DIAG_KV_SECRET_RE.sub(r"\1\2[REDACTED_SECRET]", out)
    out = out.replace("[REDACTED_API_KEY]", "[REDACTED_SECRET]")
    out = redact_diagnostics_text(out, extra_secrets=extra_secrets)
    out = _redact_home_paths(out)
    try:
        if ingest.scan_secret_content(out) is not None:
            return "[REDACTED_SECRET]"
    except Exception:
        _log.debug("_redact_diagnostics_text: secret scan failed", exc_info=True)
    return out


def _redact_diagnostics_obj(
    obj: Any, depth: int = 0, extra_secrets: list[str] | None = None
) -> Any:
    if depth > 12:
        return "[MAX_DEPTH]"
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        return _redact_diagnostics_text(obj, extra_secrets=extra_secrets)
    if isinstance(obj, list):
        return [
            _redact_diagnostics_obj(item, depth + 1, extra_secrets=extra_secrets)
            for item in obj
        ]
    if isinstance(obj, tuple):
        return [
            _redact_diagnostics_obj(item, depth + 1, extra_secrets=extra_secrets)
            for item in obj
        ]
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            key_str = str(k)
            if key_str.strip().lower() in _DIAG_SENSITIVE_KEYS:
                continue
            out[_redact_diagnostics_text(key_str, extra_secrets=extra_secrets)] = (
                _redact_diagnostics_obj(v, depth + 1, extra_secrets=extra_secrets)
            )
        return out
    return _redact_diagnostics_text(str(obj), extra_secrets=extra_secrets)


_ALLOWED_ORIGINS = frozenset(
    {
        "http://tauri.localhost",
        "https://tauri.localhost",
        "tauri://localhost",
    }
)


def _is_valid_origin(origin: str, bound_port: int) -> bool:
    """Return True if origin is Tauri or same loopback host:port (127.0.0.1 or localhost)."""
    if not origin:
        return True  # Same-origin requests omit Origin
    if origin in _ALLOWED_ORIGINS:
        return True
    return origin in (
        f"http://127.0.0.1:{bound_port}",
        f"http://localhost:{bound_port}",
    )


def _is_valid_host(host_header: str, bound_port: int) -> bool:
    """Validate Host header matches loopback binding."""
    if not host_header:
        return False
    return host_header in (
        f"127.0.0.1:{bound_port}",
        "127.0.0.1",
        "localhost",
        f"localhost:{bound_port}",
    )


# Cowork, Thinking & MCP/Plugin Global Managers (lazily constructed on first use)
_cowork_orchestrator = _LazySingletonProxy(CoworkOrchestrator)
_connected_folders_mgr = _LazySingletonProxy(ConnectedFoldersManager)
_auto_memory_mgr = _LazySingletonProxy(AutoMemoryManager)
_local_rag_store = _LazySingletonProxy(LocalRAGStore)


_PRESET_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")


def _parse_preset_id_from_path(path: str) -> str | None:
    """Safely extract and validate `<id>` from `/api/presets/<id>`."""
    raw = (path or "").strip()
    if not raw.startswith("/api/presets/"):
        return None
    tail = raw[len("/api/presets/") :]
    if not tail or "/" in tail:
        return None
    decoded = urllib.parse.unquote(tail).strip()
    if (
        not decoded
        or ".." in decoded
        or "/" in decoded
        or "\\" in decoded
        or "\x00" in decoded
        or not _PRESET_ID_RE.match(decoded)
    ):
        return None
    return decoded


_DEFAULT_LOAD_CLOUD_CONFIG_PROXY = load_cloud_config

_PROVIDER_SECRET_ENV_VARS: tuple[str, ...] = (
    "PAI_CONFIG_DIR",
    "CEREBRAS_API_KEY",
    "CLOUDFLARE_API_KEY",
    "POLLINATIONS_API_KEY",
    "KILO_API_KEY",
    "OVH_AI_KEY",
    "LLM7_API_KEY",
    "AIHORDE_API_KEY",
    "NVIDIA_API_KEY",
    "COHERE_API_KEY",
    "ZHIPU_API_KEY",
    "SILICONFLOW_API_KEY",
    "OLLAMA_CLOUD_API_KEY",
    "PAI_API_KEY",
)


def _cloud_provider_secrets_cache_key() -> tuple[Any, ...]:
    """Return a cheap invalidation key for cached cloud provider API keys."""
    providers = globals().get("CLOUD_PROVIDERS")
    get_keys_fn = globals().get("get_provider_keys")
    load_cfg_fn = globals().get("load_cloud_config")
    cloud_mod = object.__getattribute__(_cloud_ai_mod, "_resolved")
    if cloud_mod is _UNRESOLVED:
        cloud_meta: tuple[Any, ...] = (None, None, None, None, None)
    else:
        cloud_meta = (
            getattr(cloud_mod, "_CLOUD_CONFIG_CACHE_KEY", None),
            id(getattr(cloud_mod, "_CLOUD_CONFIG_CACHE_DATA", None)),
            id(getattr(cloud_mod, "load_cloud_config", None)),
            id(getattr(cloud_mod, "get_provider_keys", None)),
            id(getattr(cloud_mod, "CLOUD_PROVIDERS", None)),
        )
    env_vals = tuple(os.environ.get(k, "") for k in _PROVIDER_SECRET_ENV_VARS)
    return (
        id(providers),
        id(get_keys_fn),
        id(load_cfg_fn),
        cloud_meta,
        env_vals,
    )


def _is_unpatched_cloud_config_loader(cloud_mod: Any) -> bool:
    """Return True when cloud_mod.load_cloud_config is the real unpatched function."""
    actual_load = getattr(cloud_mod, "load_cloud_config", None)
    return (
        isinstance(actual_load, types.FunctionType)
        and getattr(actual_load, "__name__", None) == "load_cloud_config"
        and getattr(actual_load, "__module__", None)
        in ("research.cloud_ai", "cloud_ai")
    )


def _load_cloud_config_readonly(cloud_mod: Any) -> dict[str, Any]:
    """Read cloud config without copy.deepcopy when cloud_ai's stat cache is warm."""
    lock = getattr(cloud_mod, "_CLOUD_CONFIG_CACHE_LOCK", None)
    get_path = getattr(cloud_mod, "get_cloud_credentials_path", None)
    if lock is not None and callable(get_path):
        with lock:
            p = get_path()
            try:
                st = p.stat()
            except OSError:
                st = None
            if st is not None and stat.S_ISREG(st.st_mode):
                try:
                    resolved_path = str(p.resolve())
                except OSError:
                    resolved_path = str(p)
                cache_key = (resolved_path, st.st_mtime_ns, st.st_size, st.st_ino)
                cached_key = getattr(cloud_mod, "_CLOUD_CONFIG_CACHE_KEY", None)
                cached_data = getattr(cloud_mod, "_CLOUD_CONFIG_CACHE_DATA", None)
                if cached_key == cache_key and isinstance(cached_data, dict):
                    return cached_data
    return cloud_mod.load_cloud_config()


def _provide_bridge_tokens() -> list[str]:
    tokens: list[str] = []
    for tok_name in ("PAI_BRIDGE_TOKEN", "HUGUR_BRIDGE_TOKEN"):
        tok_val = globals().get(tok_name)
        if isinstance(tok_val, str) and len(tok_val) >= 6:
            tokens.append(tok_val)
    return tokens


def _provide_cloud_provider_secrets() -> list[str]:
    found: list[str] = []
    providers = globals().get("CLOUD_PROVIDERS") or {}
    get_keys_fn = globals().get("get_provider_keys")
    if callable(get_keys_fn) and providers:
        cfg = None
        load_cfg_fn = globals().get("load_cloud_config")
        if callable(load_cfg_fn):
            try:
                use_readonly = False
                if load_cfg_fn is _DEFAULT_LOAD_CLOUD_CONFIG_PROXY:
                    cloud_mod = _cloud_ai_mod._lazy_resolve()
                    if _is_unpatched_cloud_config_loader(cloud_mod):
                        cfg = _load_cloud_config_readonly(cloud_mod)
                        use_readonly = True
                if not use_readonly:
                    cfg = load_cfg_fn()
            except Exception:
                _log.debug(
                    "_provide_cloud_provider_secrets: load_cloud_config failed",
                    exc_info=True,
                )
                cfg = None
        for p_id in providers:
            try:
                if cfg is not None:
                    try:
                        keys = get_keys_fn(p_id, cfg=cfg)
                    except TypeError:
                        keys = get_keys_fn(p_id)
                else:
                    keys = get_keys_fn(p_id)
                for k_val in keys or []:
                    if isinstance(k_val, str) and len(k_val.strip()) >= 6:
                        found.append(k_val.strip())
            except Exception:
                _log.debug(
                    "_provide_cloud_provider_secrets: failed for %s",
                    p_id,
                    exc_info=True,
                )
                continue
    return found


register_token_provider(_provide_bridge_tokens)
register_runtime_secret_provider(
    _provide_cloud_provider_secrets,
    cache_key_provider=_cloud_provider_secrets_cache_key,
)


def __getattr__(name: str) -> Any:
    if name == "VaultSecurityError":
        return _attachment_vault_mod.VaultSecurityError
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
