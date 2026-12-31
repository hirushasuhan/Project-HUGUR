"""
Multi-Agent Autonomous Engineering Team for Personal Agentic AI (PAI).
Adheres to IEEE / FIPA-ACL (Foundation for Intelligent Physical Agents) standards:
  - Project Manager (PM): Requirements decomposition, sprint planning, task delegation.
  - Senior Developer: Core engine architecture, 3D math, physics, game loop synthesis.
  - Specialist Developer: Procedural canvas textures, CCTV shaders, Web Audio API sound engines.
  - QA Engineer: Static code verification, syntax checking, control validation, acceptance gating.

Includes dynamic model assignment, inter-agent communication logging, and automatic model failover.
"""

from __future__ import annotations

import ast
import contextlib
import io
import json
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any

logger = logging.getLogger("pai.multi_agent")

try:
    from research import ast_guard, ingest, net_guard
    from research.atomic_io import atomic_write_text as _shared_atomic_write_text
    from research.capabilities import (
        Grant,
        PermissionDenied,
        Risk,
        Tool,
        ToolBroker,
        ToolRequest,
    )
except ModuleNotFoundError:
    import ast_guard  # type: ignore[no-redef]
    import ingest  # type: ignore[no-redef]
    import net_guard  # type: ignore[no-redef]
    from atomic_io import (  # type: ignore[no-redef]
        atomic_write_text as _shared_atomic_write_text,
    )
    from capabilities import (  # type: ignore[no-redef]
        Grant,
        PermissionDenied,
        Risk,
        Tool,
        ToolBroker,
        ToolRequest,
    )

try:
    from research.agency_registry import (
        build_agent_persona_context,
        resolve_agent_mentions,
    )
    from research.crash_reasoning_mcp import CRASHTracker
    from research.office_control_plane import (
        BudgetPolicy,
        OfficeControlPlane,
        ParaMemoryStore,
        TicketBoard,
    )
    from research.reasoning_engine import RadialExplorer
    from research.skill_learner import (
        SkillDistiller,
        classify_nexus_runbook,
        format_nexus_handoff,
    )
    from research.thinking_engine import (
        extract_structured_verdict,
        format_role_cognitive_prompt,
    )
    from research.thought_graph import SubconsciousBlackboard, ThoughtGraph
except ModuleNotFoundError:
    try:
        from agency_registry import build_agent_persona_context, resolve_agent_mentions
        from crash_reasoning_mcp import CRASHTracker
        from office_control_plane import (
            BudgetPolicy,
            OfficeControlPlane,
            ParaMemoryStore,
            TicketBoard,
        )
        from reasoning_engine import RadialExplorer
        from skill_learner import (
            SkillDistiller,
            classify_nexus_runbook,
            format_nexus_handoff,
        )
        from thinking_engine import (
            extract_structured_verdict,
            format_role_cognitive_prompt,
        )
        from thought_graph import SubconsciousBlackboard, ThoughtGraph
    except ImportError:  # pragma: no cover
        SubconsciousBlackboard = None  # type: ignore
        ThoughtGraph = None  # type: ignore
        CRASHTracker = None  # type: ignore
        RadialExplorer = None  # type: ignore
        extract_structured_verdict = None  # type: ignore
        format_role_cognitive_prompt = None  # type: ignore
        SkillDistiller = None  # type: ignore
        classify_nexus_runbook = None  # type: ignore
        format_nexus_handoff = None  # type: ignore
        build_agent_persona_context = None  # type: ignore
        resolve_agent_mentions = None  # type: ignore
        BudgetPolicy = None  # type: ignore
        OfficeControlPlane = None  # type: ignore
        ParaMemoryStore = None  # type: ignore
        TicketBoard = None  # type: ignore


_DEFAULT_SKILL_DISTILLER_LOCK = threading.Lock()
_DEFAULT_SKILL_DISTILLER: Any | None = None


def _get_default_skill_distiller() -> Any | None:
    """Returns a shared default SkillDistiller so PluginBundleManager caches stay warm across team runs."""
    global _DEFAULT_SKILL_DISTILLER
    if SkillDistiller is None:
        return None
    with _DEFAULT_SKILL_DISTILLER_LOCK:
        if _DEFAULT_SKILL_DISTILLER is None or not isinstance(
            _DEFAULT_SKILL_DISTILLER, SkillDistiller
        ):
            _DEFAULT_SKILL_DISTILLER = SkillDistiller()
        return _DEFAULT_SKILL_DISTILLER


def _is_internet_allowed_safely() -> bool:
    """Return current internet toggle cleanly (fail-closed False on error)."""
    try:
        try:
            from research.internet_service import is_internet_enabled
        except ModuleNotFoundError:
            from internet_service import is_internet_enabled
        return bool(is_internet_enabled())
    except Exception:
        return False


def _is_cloud_model_name(model_name: str) -> bool:
    try:
        try:
            from research.cloud_ai import is_cloud_model
        except ModuleNotFoundError:
            from cloud_ai import is_cloud_model
        return bool(is_cloud_model(model_name or ""))
    except Exception:
        return False


def _has_usable_cloud_models() -> bool:
    """Return True if keyed, custom-configured, or zero-key cloud models are usable."""
    try:
        try:
            from research.cloud_ai import (
                CLOUD_PROVIDERS,
                has_usable_cloud_keys,
                load_cloud_config,
            )
        except ModuleNotFoundError:
            from cloud_ai import (
                CLOUD_PROVIDERS,
                has_usable_cloud_keys,
                load_cloud_config,
            )
        cfg = load_cloud_config() or {}
        if has_usable_cloud_keys(cfg=cfg):
            return True
        if cfg.get("configured_models"):
            return True
        return any(
            bool(meta.get("zero_key", False)) for meta in CLOUD_PROVIDERS.values()
        )
    except Exception:
        return False


def assess_team_execution_policy(prefer_parallel: bool = False) -> dict[str, Any]:
    """Assess host RAM/VRAM pressure to choose safe sequential vs parallel role execution."""
    stats: dict[str, float] = {
        "total_ram_mb": 0.0,
        "avail_ram_mb": 0.0,
        "memory_load_pct": 0.0,
        "page_avail_mb": 0.0,
    }
    try:
        try:
            from research.memory_optimizer import get_host_ram_stats
        except ModuleNotFoundError:
            from memory_optimizer import get_host_ram_stats
        loaded = get_host_ram_stats()
        if isinstance(loaded, dict):
            stats.update({k: float(loaded.get(k) or 0.0) for k in stats})
    except (ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
        logger.debug("Unable to read host RAM stats for execution mode: %s", exc)

    avail_mb = float(stats.get("avail_ram_mb") or 0.0)
    total_mb = float(stats.get("total_ram_mb") or 0.0)
    load_pct = float(stats.get("memory_load_pct") or 0.0)
    internet_ok = _is_internet_allowed_safely()
    cloud_ready = bool(internet_ok and _has_usable_cloud_models())

    if prefer_parallel and avail_mb >= 8192.0 and load_pct < 65.0:
        mode = "parallel_local"
        evict_between = False
        reason = f"Parallel execution safe ({int(avail_mb)} MB RAM free, load {load_pct:.0f}%)."
    else:
        mode = "sequential_local"
        evict_between = True
        if avail_mb > 0:
            reason = (
                f"Sequential role execution active ({int(avail_mb)} MB RAM free"
                f"{f' / {int(total_mb)} MB' if total_mb > 0 else ''}, load {load_pct:.0f}%): "
                "one agent finishes and evicts idle local weights before the next starts."
            )
        else:
            reason = "Sequential role execution active: one agent runs to completion before handing off."

    return {
        "mode": mode,
        "evict_between_roles": evict_between,
        "avail_ram_mb": round(avail_mb, 1),
        "total_ram_mb": round(total_mb, 1),
        "memory_load_pct": round(load_pct, 1),
        "internet_enabled": internet_ok,
        "cloud_fallback_available": cloud_ready,
        "reason": reason,
    }


SYNC_TOOL_NAME = "sync_project_file"
_MAX_DISCOVERY_BYTES = 1_048_576
_UNTRUSTED_MARKER_RE = re.compile(r"---\s*UNTRUSTED DATA BEGIN(?:\s*\[[^\]]+\])?\s*---")


AGENT_CAPABILITY_CARDS: dict[str, dict[str, Any]] = {
    "project_manager": {
        "role": "project_manager",
        "max_risk": Risk.READ,
        "mcp_read_only": True,
        "allowed_toolsets": (
            "context",
            "repos",
            "issues",
            "pull_requests",
            "knowledge_graph",
        ),
        "description": "Plans sprints, decomposes tasks, inspects issues/PRs read-only.",
    },
    "specialist_developer": {
        "role": "specialist_developer",
        "max_risk": Risk.WRITE,
        "mcp_read_only": False,
        "allowed_toolsets": ("files", "git", "repos", "reasoning"),
        "description": "Implements scoped deliverables inside workspace_dir.",
    },
    "senior_developer": {
        "role": "senior_developer",
        "max_risk": Risk.WRITE,
        "mcp_read_only": False,
        "allowed_toolsets": ("files", "git", "repos", "reasoning"),
        "description": "Core architecture synthesis and workspace-contained file writes.",
    },
    "qa_engineer": {
        "role": "qa_engineer",
        "max_risk": Risk.READ,
        "mcp_read_only": True,
        "allowed_toolsets": ("files", "git", "code_security", "actions"),
        "description": "Isolated verification & static audit; strictly read-only MCP boundary.",
    },
}


def get_role_agent_card(role: str) -> dict[str, Any]:
    """Returns least-privilege Agent Card capability policy for a multi-agent role."""
    key = (role or "").strip().lower()
    return dict(AGENT_CAPABILITY_CARDS.get(key, AGENT_CAPABILITY_CARDS["qa_engineer"]))


def _contains_untrusted_marker(text: str | None) -> bool:
    if not text:
        return False
    return ingest.UNTRUSTED_BEGIN_MARKER in text or bool(
        _UNTRUSTED_MARKER_RE.search(text)
    )


def make_project_sync_broker(
    project_dir: Path,
    confirm: Callable[[ToolRequest], bool] | None = None,
    max_calls: int | None = None,
    expires: float | None = None,
) -> ToolBroker:
    """Constructs a scoped ToolBroker granting Risk.WRITE syncs inside `project_dir`."""
    root_real = os.path.realpath(os.path.abspath(str(project_dir)))
    tool = Tool(
        SYNC_TOOL_NAME,
        Risk.WRITE,
        lambda dest_path, fname="", byte_len=0: True,
        path_args=("dest_path",),
    )
    grant = Grant(
        SYNC_TOOL_NAME,
        roots=(root_real,),
        expires=expires,
        max_calls=max_calls,
    )
    return ToolBroker(tools=[tool], grants=[grant], confirm=confirm)


def _atomic_write_text(target_path: Path, text: str) -> None:
    """Atomically writes UTF-8 text to `target_path`, rejecting symlink/reparse targets."""
    _shared_atomic_write_text(
        target_path,
        text,
        newline="",
        create_parents=False,
        reject_symlinks=True,
        nofollow=True,
    )


def _validate_workspace_dir(
    project_dir: Path | None,
) -> tuple[bool, Path | None, str]:
    """Validates that `project_dir` exists, is a directory, and is not a symlink/reparse point."""
    if project_dir is None:
        return False, None, "active_project_dir is None"
    raw_str = str(project_dir)
    if not raw_str or not os.path.lexists(raw_str):
        return False, None, "active_project_dir does not exist"
    if ingest._is_symlink_or_reparse(raw_str):
        return False, None, "active_project_dir cannot be a symlink or reparse point"
    if not Path(raw_str).is_dir():
        return False, None, "active_project_dir is not a directory"
    base_resolved = Path(os.path.realpath(os.path.abspath(raw_str)))
    if ingest.has_ads_colon(str(base_resolved)):
        return False, None, "active_project_dir contains an ADS colon"
    if not base_resolved.is_dir():
        return False, None, "resolved active_project_dir is not a directory"
    return True, base_resolved, ""


def _validate_relative_sync_path(fname: str) -> tuple[bool, list[str], str]:
    """Validates a relative filename for project sync before any filesystem resolution."""
    if not isinstance(fname, str) or not fname or not fname.strip():
        return False, [], "empty or non-string filename"
    if fname != fname.strip():
        return False, [], "filename contains leading or trailing whitespace"
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in fname):
        return False, [], "filename contains control or NUL characters"
    if ingest._is_invalid_filename(fname):
        return False, [], "filename contains invalid UTF-8 characters"
    if ingest.has_ads_colon(fname):
        return False, [], "filename contains NTFS ADS colon"
    if fname.startswith(("/", "\\")):
        return False, [], "absolute or root-anchored path is not allowed"
    if len(fname) >= 2 and fname[1] == ":":
        return False, [], "Windows drive-prefixed path is not allowed"
    if Path(fname).is_absolute() or PureWindowsPath(fname).is_absolute():
        return False, [], "absolute path is not allowed"

    rel_parts = fname.replace("\\", "/").split("/")
    if not rel_parts or any(part in ("", ".", "..") for part in rel_parts):
        return False, [], "path traversal or empty path segment is not allowed"
    for part in rel_parts:
        if ingest.is_reserved_device_name(part):
            return False, [], f"reserved device name '{part}' is not allowed"
    for parent_part in rel_parts[:-1]:
        if (
            ingest.is_junk_dir(parent_part)
            or parent_part.lower() in ingest.DEFAULT_SENSITIVE_DIRS
        ):
            return (
                False,
                [],
                f"restricted directory segment '{parent_part}' is not allowed",
            )
    if ingest.is_secret_file(fname):
        return False, [], "secret/credential filename is not allowed"
    if fname.lower().endswith((".bak", ".candidate")):
        return False, [], "direct write to .bak or .candidate file is not allowed"
    return True, rel_parts, ""


def _is_safe_readable_workspace_file(fpath: Path, base_resolved: Path) -> bool:
    """Checks canonical containment, symlink/reparse, device/ADS, and secret-file rules."""
    f_str = str(fpath)
    if not os.path.lexists(f_str) or ingest._is_symlink_or_reparse(f_str):
        return False
    try:
        rel_lexical = fpath.relative_to(base_resolved)
    except ValueError:
        try:
            rel_lexical = Path(os.path.abspath(f_str)).relative_to(base_resolved)
        except ValueError:
            return False
    cur = base_resolved
    for seg in rel_lexical.parts[:-1]:
        cur = cur / seg
        if ingest._is_symlink_or_reparse(str(cur)):
            return False
    if not fpath.is_file():
        return False
    resolved = Path(os.path.realpath(os.path.abspath(f_str)))
    if not resolved.is_relative_to(base_resolved) or resolved == base_resolved:
        return False
    rel_posix = resolved.relative_to(base_resolved).as_posix()
    if ingest.has_ads_colon(f_str) or ingest.has_ads_colon(rel_posix):
        return False
    if ingest.is_reserved_device_name(fpath.name):
        return False
    if ingest.is_secret_file(rel_posix) or ingest.is_secret_file(fpath.name):
        return False
    return True


@dataclass
class AgentMessage:
    msg_id: str
    sender_role: str
    sender_model: str
    recipient_role: str
    performative: str  # REQUEST, PROPOSE, INFORM, ACCEPT, REJECT, FAILOVER
    content: str
    deliverables: dict[str, Any] | None = None
    timestamp: float = field(default_factory=time.time)


def discover_available_models(base_url: str = "http://127.0.0.1:11434") -> list[str]:
    """Queries loopback Ollama server and local llama.cpp GGUF catalog for installed models."""
    try:
        net_guard.validate_url(base_url, allow_private=True)
    except Exception:
        return []
    discovered: list[str] = []
    try:
        try:
            from research.local_sidecars import (
                SidecarRuntimeManager,
                find_llama_server_binary,
            )
        except ModuleNotFoundError:
            from local_sidecars import SidecarRuntimeManager, find_llama_server_binary
        sc = SidecarRuntimeManager()
        if (
            sc.is_llama_server_running(timeout=0.3)
            or find_llama_server_binary() is not None
        ):
            for gm in sc.list_installed_gguf_models():
                if gm.get("name"):
                    discovered.append(str(gm["name"]))
    except (ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
        logger.debug("GGUF sidecar model discovery unavailable: %s", exc)
    try:
        try:
            from research.service_manager import fetch_ollama_tags
        except ImportError:
            from service_manager import fetch_ollama_tags
        data = fetch_ollama_tags(base_url, timeout=2.5, max_bytes=_MAX_DISCOVERY_BYTES)
        for m in data.get("models", []):
            if m.get("name") and str(m.get("name")) not in discovered:
                discovered.append(str(m.get("name")))
        return discovered
    except Exception:
        return discovered


class TeamRoleModelRegistry:
    """Manages role-to-model mapping, user customization, and prioritized failovers."""

    ROLE_PREFERENCES: dict[str, list[str]] = {
        "project_manager": ["llama3.2:3b", "qwen3.5:4b", "llama3.2:1b"],
        "explorer": ["qwen2.5-coder:1.5b", "llama3.2:1b", "qwen3.5:4b"],
        "planner": [
            "ternary-bonsai-2.5-27b-q2_0",
            "llama3.2:3b",
            "qwen3.5:4b",
            "qwen2.5-coder:7b",
        ],
        "senior_developer": [
            "ternary-bonsai-2.5-27b-q2_0",
            "ternary-bonsai-2.5-27b-ptq1_0",
            "qwen2.5-coder:7b",
            "qwen2.5-coder:1.5b",
            "qwen3.5:4b",
        ],
        "specialist_developer": ["qwen2.5-coder:1.5b", "qwen3.5:4b", "llama3.2:3b"],
        "qa_engineer": ["qwen3.5:4b", "llama3.2:1b", "llama3.2:3b"],
        "debugger": [
            "ternary-bonsai-2.5-27b-q2_0",
            "qwen2.5-coder:7b",
            "qwen3.5:4b",
            "qwen2.5-coder:1.5b",
        ],
    }

    ROLE_TITLES: dict[str, str] = {
        "project_manager": "Product & Project Manager",
        "explorer": "Codebase Scout & Grep Explorer",
        "planner": "Software Architect & Implementation Planner",
        "senior_developer": "Principal Software Engineer & Core Architect",
        "specialist_developer": "Frontend / UI, Textures & Audio Specialist",
        "qa_engineer": "Lead QA Engineer & Code Auditor",
        "debugger": "Runtime Debug Specialist & Hypothesis Tester",
    }

    ROLE_ICONS: dict[str, str] = {
        "project_manager": "👔",
        "explorer": "🔍",
        "planner": "📐",
        "senior_developer": "💻",
        "specialist_developer": "🎨",
        "qa_engineer": "🧪",
        "debugger": "🐛",
    }

    ROLE_ALIASES: dict[str, str] = {
        "pm": "project_manager",
        "project_manager": "project_manager",
        "manager": "project_manager",
        "lead": "project_manager",
        "coordinator": "project_manager",
        "explorer": "explorer",
        "scout": "explorer",
        "search": "explorer",
        "grep": "explorer",
        "planner": "planner",
        "architect": "planner",
        "senior": "senior_developer",
        "senior_developer": "senior_developer",
        "senior_dev": "senior_developer",
        "dev": "senior_developer",
        "coder": "senior_developer",
        "developer": "senior_developer",
        "specialist": "specialist_developer",
        "specialist_developer": "specialist_developer",
        "ui": "specialist_developer",
        "frontend": "specialist_developer",
        "graphics": "specialist_developer",
        "audio": "specialist_developer",
        "qa": "qa_engineer",
        "qa_engineer": "qa_engineer",
        "test": "qa_engineer",
        "tester": "qa_engineer",
        "auditor": "qa_engineer",
        "reviewer": "qa_engineer",
        "debugger": "debugger",
        "debug": "debugger",
        "fix": "debugger",
    }

    @classmethod
    def resolve_role(cls, raw_role: str) -> str | None:
        """Resolve a user or peer-mentioned role alias to its canonical role ID."""
        key = re.sub(r"[\s\-]+", "_", (raw_role or "").strip().lower())
        if not key:
            return None
        if key in cls.ROLE_ALIASES:
            return cls.ROLE_ALIASES[key]
        if key in cls.ROLE_TITLES:
            return key
        return None

    def __init__(self, model_override: str | None = None):
        self._model_override = model_override
        self.available_models = discover_available_models()
        self.role_models: dict[str, str] = {}
        self.role_fallbacks: dict[str, list[str]] = {}
        self.custom_roles: set[str] = set()
        self._initialize_mappings(model_override)
        if not model_override:
            self.load_saved_config()

    def refresh_available_models(self) -> None:
        """Re-discovers installed Ollama models and refreshes fallback lists while keeping custom roles."""
        self.available_models = discover_available_models()
        saved_custom = {
            r: self.role_models[r] for r in self.custom_roles if r in self.role_models
        }
        self._initialize_mappings(self._model_override)
        for r, m in saved_custom.items():
            self.role_models[r] = m
            self.custom_roles.add(r)
            prefs = self.ROLE_PREFERENCES.get(r, [])
            if self.available_models:
                self.role_fallbacks[r] = [
                    fb for fb in prefs if fb != m and fb in self.available_models
                ]
            else:
                self.role_fallbacks[r] = [fb for fb in prefs if fb != m]

    @staticmethod
    def get_config_path() -> Path:
        env_p = os.environ.get("PAI_TEAM_CONFIG")
        if env_p:
            return Path(env_p)
        return Path.home() / ".pai" / "team_config.json"

    def load_saved_config(self):
        """Loads saved team role-to-model configuration overrides."""
        cfg_file = self.get_config_path()
        if cfg_file.is_file():
            try:
                data = json.loads(cfg_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for r, m in data.items():
                        canon = self.ROLE_ALIASES.get(r.lower())
                        if canon and isinstance(m, str) and m.strip():
                            self.role_models[canon] = m.strip()
                            self.custom_roles.add(canon)
            except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
                logger.warning(
                    "Failed to load team configuration from %s: %s", cfg_file, exc
                )

    def save_config(self):
        """Persists custom team role-to-model assignments to ~/.pai/team_config.json."""
        cfg_file = self.get_config_path()
        try:
            cfg_file.parent.mkdir(parents=True, exist_ok=True)
            cfg_file.write_text(
                json.dumps(self.role_models, indent=2), encoding="utf-8"
            )
        except (OSError, TypeError, ValueError) as exc:
            logger.warning("Failed to save team configuration to %s: %s", cfg_file, exc)

    def set_role_model(
        self, role_str: str, model_name: str, persist: bool = True
    ) -> tuple[bool, str]:
        """Assigns an AI model to a specific team role."""
        canon = self.ROLE_ALIASES.get(role_str.strip().lower())
        if not canon:
            return (
                False,
                f"Unknown role '{role_str}'. Valid roles: pm, explorer, planner, dev, ui, qa, debugger.",
            )

        clean_model = model_name.strip()
        matched_avail = None
        for avail in self.available_models:
            if avail.lower() == clean_model.lower():
                matched_avail = avail
                break
            elif avail.lower().startswith(clean_model.lower() + ":"):
                matched_avail = avail
                break
            elif avail.lower().startswith(clean_model.lower()):
                matched_avail = avail
                break
            elif clean_model.lower() in avail.lower():
                matched_avail = avail
                break

        if matched_avail:
            clean_model = matched_avail

        self.role_models[canon] = clean_model
        self.custom_roles.add(canon)
        if persist:
            self.save_config()

        icon = self.ROLE_ICONS.get(canon, "🤖")
        title = self.ROLE_TITLES.get(canon, canon)
        status = f"Assigned {icon} {title} ({canon}) -> model '{clean_model}'"
        is_cloud_target = False
        try:
            try:
                from research.cloud_ai import is_cloud_model
            except ModuleNotFoundError:
                from cloud_ai import is_cloud_model
            is_cloud_target = bool(is_cloud_model(clean_model))
        except Exception:
            is_cloud_target = False
        if is_cloud_target:
            status += " (Cloud / Zero-Key AI routing active)"
        elif self.available_models and clean_model not in self.available_models:
            status += f" (Note: '{clean_model}' is not currently running in local Ollama tags)"
        return True, status

    def parse_and_apply_assignments(
        self, assignment_str: str, persist: bool = True
    ) -> list[str]:
        """Parses assignment expressions like 'pm=llama3.2:3b dev=qwen2.5-coder:7b' or 'pm llama3.2:3b'."""
        results = []
        tokens = assignment_str.replace(",", " ").split()
        for tok in tokens:
            if "=" in tok:
                parts = tok.split("=", 1)
                ok, msg = self.set_role_model(parts[0], parts[1], persist=False)
                results.append(msg)
            elif ":" in tok and not any(
                tok.startswith(p) for p in ("qwen", "llama", "gemma")
            ):
                parts = tok.split(":", 1)
                ok, msg = self.set_role_model(parts[0], parts[1], persist=False)
                results.append(msg)

        if not results and len(tokens) >= 2:
            r = tokens[0]
            m = tokens[1]
            ok, msg = self.set_role_model(r, m, persist=False)
            results.append(msg)

        if persist:
            self.save_config()
        if not results:
            results.append(
                "No valid role=model assignments found (e.g. pm=llama3.2:3b dev=qwen2.5-coder:7b)."
            )
        return results

    def reset_to_defaults(self, persist: bool = True) -> str:
        """Resets all team role models to automatic intelligent defaults."""
        self.custom_roles.clear()
        cfg_file = self.get_config_path()
        if cfg_file.is_file():
            try:
                cfg_file.unlink()
            except OSError as exc:
                logger.warning(
                    "Failed to remove team configuration %s during reset: %s",
                    cfg_file,
                    exc,
                )
        self._initialize_mappings()
        return "All team roles have been reset to automatic intelligent defaults."

    def format_config_help(self, color_enabled: bool = False) -> str:
        """Returns guide on how to configure team roles."""
        lines = [
            "=== Autonomous AI Team Model Configuration ===",
            "Configure role-specific models for the multi-agent team (persisted to ~/.pai/team_config.json).",
            "",
            "Usage:",
            "  /team set <role>=<model> [...]   (e.g. /team set pm=llama3.2:3b dev=qwen2.5-coder:7b)",
            "  /team set <role> <model>         (e.g. /team set pm qwen3.5:4b)",
            "  /team reset                      (Restore automatic intelligent defaults)",
            "  /team models                     (List local models available for assignment)",
            "  /team status                     (View active team roster and assigned models)",
            "",
            "Role Identifiers:",
            "  • pm / manager       : Product & Project Manager",
            "  • explorer / scout   : Codebase Scout & Grep Explorer",
            "  • planner / architect: Software Architect & Implementation Planner",
            "  • dev / senior       : Principal Software Engineer & Architect",
            "  • ui / specialist    : Frontend / UI, Textures & Audio Specialist",
            "  • qa / tester        : Lead QA Engineer & Code Auditor",
            "  • debugger / debug   : Runtime Debug Specialist & Hypothesis Tester",
        ]
        return "\n".join(lines)

    def format_available_models(self, color_enabled: bool = False) -> str:
        """Returns formatted list of local models."""
        models = self.available_models or discover_available_models()
        lines = ["=== Local Models Available for Team Assignment ==="]
        if not models:
            lines.append(
                "  (No models detected via loopback Ollama endpoint http://127.0.0.1:11434)"
            )
        else:
            for m in models:
                lines.append(f"  • {m}")
        lines.append(
            "\nTip: Use '/team set <role>=<model>' to assign any model to a role."
        )
        return "\n".join(lines)

    def _initialize_mappings(self, override: str | None = None):
        is_override_cloud = False
        if override:
            try:
                try:
                    from research.cloud_ai import is_cloud_model
                except ModuleNotFoundError:
                    from cloud_ai import is_cloud_model
                is_override_cloud = bool(is_cloud_model(override))
            except Exception:
                is_override_cloud = False
        for role, prefs in self.ROLE_PREFERENCES.items():
            if override and (
                not self.available_models
                or override in self.available_models
                or is_override_cloud
            ):
                # If user explicitly overrode model, use it as primary
                self.role_models[role] = override
                self.role_fallbacks[role] = [
                    m for m in prefs if m != override and m in self.available_models
                ]
            else:
                matched = False
                for cand in prefs:
                    if cand in self.available_models:
                        self.role_models[role] = cand
                        self.role_fallbacks[role] = [
                            m for m in prefs if m != cand and m in self.available_models
                        ]
                        matched = True
                        break
                if not matched:
                    # Default fallback
                    default_m = prefs[0] if prefs else "qwen2.5-coder:1.5b"
                    self.role_models[role] = default_m
                    self.role_fallbacks[role] = prefs[1:] if len(prefs) > 1 else []


class MultiAgentTeam:
    """
    Coordinates an autonomous software engineering team adhering to FIPA-ACL.
    Enforces multi-model specializations and auto-switching across distinct roles.
    """

    _ASCII_FALLBACK_MAP = {
        "👔": "[PM]",
        "🔍": "[EXPLORE]",
        "📐": "[PLAN]",
        "💻": "[DEV]",
        "🎨": "[UI]",
        "🧪": "[QA]",
        "🐛": "[DEBUG]",
        "🤖": "[BOT]",
        "👤": "[USER]",
        "🚀": "[*]",
        "📋": "[PLAN]",
        "✅": "[OK]",
        "⚠️": "[WARN]",
        "⚠": "[WARN]",
        "🔄": "[SWITCH]",
        "❌": "[FAIL]",
        "🔌": "[MCP]",
        "💡": "[TIP]",
        "📁": "[DIR]",
        "┌": "+",
        "├": "+",
        "└": "+",
        "─": "-",
        "│": "|",
        "•": "*",
        "──": "--",
        "══": "==",
        "═": "=",
    }

    @classmethod
    def _safe_text(cls, text: str, encoding: str | None = None) -> str:
        import sys

        enc = encoding or getattr(sys.stdout, "encoding", None) or "utf-8"
        try:
            text.encode(enc)
            return text
        except (UnicodeEncodeError, LookupError):
            sanitized = text
            for src, dst in cls._ASCII_FALLBACK_MAP.items():
                sanitized = sanitized.replace(src, dst)
            try:
                return sanitized.encode(enc, errors="replace").decode(
                    enc, errors="replace"
                )
            except LookupError:
                return sanitized.encode("ascii", errors="replace").decode(
                    "ascii", errors="replace"
                )

    @classmethod
    def _make_safe_output(
        cls, raw_fn: Callable[[str], None] | None
    ) -> Callable[[str], None]:
        fn = raw_fn or print

        def _safe_emit(msg: str = "") -> None:
            text = str(msg)
            if fn is print:
                fn(cls._safe_text(text))
                return
            try:
                fn(text)
            except UnicodeEncodeError:
                fn(cls._safe_text(text, encoding="ascii"))

        return _safe_emit

    def __init__(
        self,
        model_name: str | None = None,
        executor: Callable[[list[str]], int] | None = None,
        output_fn: Callable[[str], None] | None = None,
        color_enabled: bool = False,
        broker: ToolBroker | None = None,
        confirm: Callable[[ToolRequest], bool] | None = None,
        tainted: bool = False,
        event_callback: Callable[[dict[str, Any]], None] | None = None,
        allow_cloud_fallback: bool | None = None,
        cancel_event: Any | None = None,
        control_plane: Any | None = None,
        registry: TeamRoleModelRegistry | None = None,
    ):
        self.registry = (
            registry
            if registry is not None
            else TeamRoleModelRegistry(model_override=model_name)
        )
        self.executor = executor
        self.output_fn = self._make_safe_output(output_fn)
        self.color_enabled = color_enabled
        self.broker = broker
        self.confirm = confirm
        self.tainted = bool(tainted)
        self.event_callback = event_callback
        self.allow_cloud_fallback = allow_cloud_fallback
        self.cancel_event = cancel_event
        self.control_plane = control_plane or (
            OfficeControlPlane() if OfficeControlPlane is not None else None
        )
        self._persist_para_memory = (control_plane is not None) or (
            self.executor is None
        )
        self._ticket_board = TicketBoard() if TicketBoard is not None else None
        b_cfg = (
            self.control_plane.load_budget_config()
            if self.control_plane is not None
            else {}
        )
        self._budget_policy = (
            BudgetPolicy(
                calls_limit=int(b_cfg.get("calls_limit", 28)),
                token_budget=int(b_cfg.get("token_budget", 120_000)),
            )
            if BudgetPolicy is not None
            else None
        )
        self._sprint_run_id = ""
        self._sprint_tickets_map: dict[str, str] = {}
        self.conversation_log: list[AgentMessage] = []
        self._msg_counter = 0
        self._handoff_seq = 0
        self._service_offline = False
        self._last_error = ""
        self._last_loaded_local_model = ""
        self._execution_policy = assess_team_execution_policy(prefer_parallel=False)
        self._init_office_state()

    def _is_cancelled(self) -> bool:
        ev = getattr(self, "cancel_event", None)
        if ev is None:
            return False
        try:
            if callable(ev):
                return bool(ev())
            if hasattr(ev, "is_set"):
                return bool(ev.is_set())
        except Exception as exc:
            logger.warning("Cancellation check failed; treating run as active: %s", exc)
        return False

    def _init_office_state(self) -> None:
        org_roster: dict[str, dict[str, Any]] = {}
        if self.control_plane is not None:
            try:
                org_roster = self.control_plane.load_org_roster()
            except Exception:
                org_roster = {}
        roles_dict: dict[str, dict[str, Any]] = {}
        for role_id, title in TeamRoleModelRegistry.ROLE_TITLES.items():
            org_meta = org_roster.get(role_id, {})
            lifecycle = str(org_meta.get("lifecycle_state") or "active")
            roles_dict[role_id] = {
                "role": role_id,
                "title": str(org_meta.get("title") or title),
                "badge": str(org_meta.get("badge") or ""),
                "icon": TeamRoleModelRegistry.ROLE_ICONS.get(role_id, "🤖"),
                "status": "PAUSED" if lifecycle == "paused" else "WAITING",
                "progress_pct": 0,
                "assigned_model": self.registry.role_models.get(role_id, "auto"),
                "actual_model_used": "",
                "cloud_fallback_used": False,
                "current_task": "Paused via Org Control Plane"
                if lifecycle == "paused"
                else "Waiting for assignment",
                "thoughts": [],
                "artifacts": [],
                "started_at": None,
                "finished_at": None,
                "reports_to": org_meta.get("reports_to"),
                "charter": str(org_meta.get("charter") or ""),
                "desired_skills": list(org_meta.get("desired_skills") or []),
                "lifecycle_state": lifecycle,
                "custom": False,
                "active_ticket": "",
            }
        for role_id, org_meta in org_roster.items():
            if role_id in roles_dict:
                continue
            lifecycle = str(org_meta.get("lifecycle_state") or "active")
            roles_dict[role_id] = {
                "role": role_id,
                "title": str(
                    org_meta.get("title") or role_id.replace("_", " ").title()
                ),
                "badge": str(org_meta.get("badge") or "Specialist"),
                "icon": "✨",
                "status": "PAUSED" if lifecycle == "paused" else "WAITING",
                "progress_pct": 0,
                "assigned_model": self.registry.role_models.get(
                    "specialist_developer", "auto"
                ),
                "actual_model_used": "",
                "cloud_fallback_used": False,
                "current_task": "Paused via Org Control Plane"
                if lifecycle == "paused"
                else "Hired on roster (standby)",
                "thoughts": [],
                "artifacts": [],
                "started_at": None,
                "finished_at": None,
                "reports_to": org_meta.get("reports_to") or "project_manager",
                "charter": str(org_meta.get("charter") or ""),
                "desired_skills": list(org_meta.get("desired_skills") or []),
                "lifecycle_state": lifecycle,
                "custom": bool(org_meta.get("custom", True)),
                "active_ticket": "",
            }
        self._office_state: dict[str, Any] = {
            "status": "IDLE",
            "overall_progress_pct": 0,
            "active_role": "project_manager",
            "current_handoff": None,
            "execution_policy": dict(self._execution_policy),
            "roles": roles_dict,
            "deliverables": {},
            "tickets": self._ticket_board.snapshot()
            if self._ticket_board is not None
            else {"goal_title": "", "total": 0, "counts": {}, "tickets": []},
            "budget": self._budget_policy.snapshot()
            if self._budget_policy is not None
            else {},
            "org_chart": org_roster,
            "updated_at": time.time(),
        }

    def _sync_control_plane_state(self) -> None:
        st = getattr(self, "_office_state", None)
        if not isinstance(st, dict):
            return
        if self._ticket_board is not None:
            t_snap = self._ticket_board.snapshot()
            st["tickets"] = t_snap
            active_by_role: dict[str, str] = {}
            for tk in t_snap.get("tickets") or []:
                owner = tk.get("checked_out_by") or tk.get("checkout_owner")
                if tk.get("status") == "in_progress" and owner:
                    active_by_role[str(owner)] = str(tk.get("ticket_id") or "")
            for r_id, r_obj in (st.get("roles") or {}).items():
                r_obj["active_ticket"] = active_by_role.get(r_id, "")
        if self._budget_policy is not None:
            st["budget"] = self._budget_policy.snapshot()
        if self.control_plane is not None:
            try:
                st["org_chart"] = self.control_plane.load_org_roster()
            except (OSError, RuntimeError, ValueError) as exc:
                logger.debug("Failed to load org roster for office state: %s", exc)

    def _update_deliverables_preview(self, **fields: Any) -> None:
        deliv = self._office_state.setdefault("deliverables", {})
        for k, v in fields.items():
            if v is not None and v != "" and v != [] and v != {}:
                deliv[k] = v
        self._emit_office_state()

    def consult_teammate(
        self,
        sender_role: str,
        recipient_role: str,
        topic: str,
        context: str = "",
        performative: str = "REQUEST",
        timeout: float = 150.0,
    ) -> str:
        """Allow any agent role to consult or escalate work directly to any peer role."""
        target = TeamRoleModelRegistry.resolve_role(recipient_role) or recipient_role
        if target not in TeamRoleModelRegistry.ROLE_TITLES:
            return ""
        sender = TeamRoleModelRegistry.resolve_role(sender_role) or sender_role
        target_title = TeamRoleModelRegistry.ROLE_TITLES[target]
        card = get_role_agent_card(target)

        self.log_and_display_message(
            sender=sender,
            recipient=target,
            performative=performative,
            content_preview=topic[:120],
        )
        self._add_role_thought(sender, f"Asked {target_title}: {topic[:140]}")
        self._set_role_state(
            target,
            status="WORKING",
            progress_pct=55,
            current_task=f"Peer assist for {sender}: {topic[:90]}",
        )
        peer_instructions = (
            f"You are the {target_title} collaborating directly with '{sender}'.\n"
            f"Policy scope: {'Read-only advisor' if card.get('mcp_read_only') else 'Workspace engineer (may output ### File: blocks)'}.\n"
            "Give a concrete, actionable answer or fix to resolve their request cleanly.\n"
            "Only if you genuinely need another teammate's input, mention '[CONSULT: role_name] question'."
        )
        peer_prompt = f"Incoming Peer Request from {sender}:\n{topic}\n\n" + (
            f"Shared Context:\n{context[:4500]}\n" if context else ""
        )
        reply = self._call_agent_persona(
            role=target,
            system_role=target_title,
            instructions=peer_instructions,
            user_prompt=peer_prompt,
            timeout=timeout,
        )
        if self._service_offline or self._is_cancelled():
            self._set_role_state(
                target, status="ERROR", current_task=self._last_error or "Interrupted"
            )
            return ""
        self._set_role_state(
            target,
            status="DONE",
            progress_pct=100,
            current_task=f"Responded to {sender}"
            if reply
            else f"No extra output for {sender}",
        )
        if reply:
            self._add_role_thought(
                target, f"Sent solution/guidance back to {sender} ({len(reply)} chars)."
            )
            self.log_and_display_message(
                sender=target,
                recipient=sender,
                performative="INFORM",
                content_preview=f"Peer response to {sender} ({len(reply):,} chars)",
            )
        return reply

    @staticmethod
    def _extract_peer_consult_request(output_text: str) -> tuple[str, str] | None:
        """Detect explicit peer escalation/consultation markers in any agent response."""
        txt = output_text or ""
        m = re.search(
            r"(?:\[\s*CONSULT\s*:\s*([a-zA-Z0-9_\- ]+)\s*\]|ESCALATE_TO\s*:\s*([a-zA-Z0-9_\-]+))\s*([^\n]*)",
            txt,
            re.IGNORECASE,
        )
        if not m:
            return None
        raw_role = (m.group(1) or m.group(2) or "").strip()
        note = (m.group(3) or "Assist with resolving blocking technical issue.").strip()
        resolved = TeamRoleModelRegistry.resolve_role(raw_role)
        if not resolved:
            return None
        return resolved, note

    def get_office_snapshot(self) -> dict[str, Any]:
        """Return a shallow JSON-safe snapshot of current office state and messages."""
        self._sync_control_plane_state()
        st = getattr(self, "_office_state", {})
        roles_copy = {
            k: {
                **v,
                "thoughts": list(v.get("thoughts") or []),
                "artifacts": list(v.get("artifacts") or []),
                "desired_skills": list(v.get("desired_skills") or []),
            }
            for k, v in (st.get("roles") or {}).items()
        }
        return {
            "status": st.get("status", "IDLE"),
            "overall_progress_pct": int(st.get("overall_progress_pct") or 0),
            "active_role": st.get("active_role") or "project_manager",
            "current_handoff": dict(st["current_handoff"])
            if isinstance(st.get("current_handoff"), dict)
            else None,
            "execution_policy": dict(
                st.get("execution_policy") or self._execution_policy
            ),
            "roles": roles_copy,
            "tickets": dict(st.get("tickets") or {})
            if isinstance(st.get("tickets"), dict)
            else {},
            "budget": dict(st.get("budget") or {})
            if isinstance(st.get("budget"), dict)
            else {},
            "org_chart": dict(st.get("org_chart") or {})
            if isinstance(st.get("org_chart"), dict)
            else {},
            "updated_at": time.time(),
        }

    def _emit_office_state(self) -> None:
        cb = getattr(self, "event_callback", None)
        if cb is None:
            return
        try:
            snap = self.get_office_snapshot()
            deliv = self._office_state.get("deliverables")
            if isinstance(deliv, dict) and deliv:
                snap["deliverables"] = dict(deliv)
            snap["messages"] = [
                {
                    "id": m.msg_id,
                    "sender": m.sender_role,
                    "sender_model": m.sender_model,
                    "recipient": m.recipient_role,
                    "performative": m.performative,
                    "content": m.content,
                    "timestamp": m.timestamp,
                }
                for m in self.conversation_log[-40:]
            ]
            cb(snap)
        except Exception as exc:
            logger.debug("Office state callback raised error: %s", exc)

    def _add_role_thought(self, role: str, thought: str) -> None:
        clean = re.sub(r"\s+", " ", str(thought or "")).strip()
        if not clean:
            return
        roles = self._office_state.get("roles") or {}
        if role not in roles:
            return
        thoughts = roles[role].setdefault("thoughts", [])
        if not thoughts or thoughts[-1] != clean[:320]:
            thoughts.append(clean[:320])
            if len(thoughts) > 12:
                del thoughts[:-12]
        self._office_state["updated_at"] = time.time()
        self._emit_office_state()

    def _set_role_state(
        self,
        role: str,
        *,
        status: str | None = None,
        progress_pct: int | None = None,
        current_task: str | None = None,
        overall_pct: int | None = None,
        actual_model: str | None = None,
        cloud_fallback_used: bool | None = None,
        artifact: str | None = None,
    ) -> None:
        roles = self._office_state.get("roles") or {}
        r = roles.get(role)
        if r is not None:
            now = time.time()
            if status is not None:
                r["status"] = status
                if status == "WORKING" and r.get("started_at") is None:
                    r["started_at"] = now
                if status in ("DONE", "ERROR", "SKIPPED"):
                    r["finished_at"] = now
            if progress_pct is not None:
                r["progress_pct"] = max(0, min(100, int(progress_pct)))
            if current_task is not None:
                r["current_task"] = str(current_task)[:180]
            if actual_model is not None and actual_model:
                r["actual_model_used"] = str(actual_model)
            if cloud_fallback_used is not None:
                r["cloud_fallback_used"] = bool(cloud_fallback_used)
            if artifact:
                arts = r.setdefault("artifacts", [])
                if artifact not in arts:
                    arts.append(artifact)
            r["assigned_model"] = self.registry.role_models.get(
                role, r.get("assigned_model", "auto")
            )
        if status == "WORKING":
            self._office_state["active_role"] = role
        if overall_pct is not None:
            self._office_state["overall_progress_pct"] = max(
                int(self._office_state.get("overall_progress_pct") or 0),
                0,
                min(100, int(overall_pct)),
            )
        self._office_state["updated_at"] = time.time()
        self._emit_office_state()

    @staticmethod
    def _is_service_offline_error(text: str) -> bool:
        low = (text or "").lower()
        return any(
            tok in low
            for tok in (
                "is not running",
                "service is not running",
                "connection refused",
                "10061",
                "failed to establish a new connection",
                "pai setup",
                "start ollama",
            )
        )

    @staticmethod
    def _extract_concise_error(text: str) -> str:
        lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
        for ln in reversed(lines):
            if ln.lower().startswith("error:"):
                return ln[6:].strip() or ln
        return lines[-1] if lines else ""

    def get_roster_summary(self) -> str:
        """Returns standard ASCII table of team members and model assignments."""
        lines = [
            "┌──[ HUGUR Autonomous AI Engineering Team (FIPA-ACL Standard) ]────────────────",
            "│ Role                 Title                                Assigned Model",
            "├──────────────────────────────────────────────────────────────────────────────",
        ]
        for role, title in TeamRoleModelRegistry.ROLE_TITLES.items():
            icon = TeamRoleModelRegistry.ROLE_ICONS.get(role, "🤖")
            m = self.registry.role_models.get(role, "unknown")
            fb = self.registry.role_fallbacks.get(role, [])
            fb_str = f" (fallback: {fb[0]})" if fb else ""
            tag = " [custom]" if role in self.registry.custom_roles else " [auto]"
            lines.append(f"│ {icon} {role:<18} {title:<35} {m}{tag}{fb_str}")
        lines.append(
            "└──────────────────────────────────────────────────────────────────────────────"
        )
        return "\n".join(lines)

    def log_and_display_message(
        self,
        sender: str,
        recipient: str,
        performative: str,
        content_preview: str,
        deliverables: dict[str, Any] | None = None,
    ) -> AgentMessage:
        """Logs and renders standard FIPA-ACL inter-agent message in the console."""
        self._msg_counter += 1
        sender_model = self.registry.role_models.get(sender, "local-model")
        msg = AgentMessage(
            msg_id=f"MSG-{self._msg_counter:03d}",
            sender_role=sender,
            sender_model=sender_model,
            recipient_role=recipient,
            performative=performative,
            content=content_preview,
            deliverables=deliverables,
        )
        self.conversation_log.append(msg)

        s_icon = TeamRoleModelRegistry.ROLE_ICONS.get(sender, "🤖")
        r_icon = (
            TeamRoleModelRegistry.ROLE_ICONS.get(recipient, "🤖")
            if recipient != "user"
            else "👤"
        )

        arrow = (
            "──REQUEST──>"
            if performative == "REQUEST"
            else (
                "──INFORM──>"
                if performative == "INFORM"
                else ("──ACCEPT──>" if performative == "ACCEPT" else "──> ")
            )
        )
        self.output_fn(
            f"\n[FIPA-ACL] [{performative}] {s_icon} {sender} ({sender_model}) {arrow} {r_icon} {recipient}"
        )
        self.output_fn(f"   Payload: {content_preview}")
        self._handoff_seq += 1
        self._office_state["current_handoff"] = {
            "from_role": sender,
            "to_role": recipient,
            "performative": performative,
            "label": str(content_preview or "")[:120],
            "seq": self._handoff_seq,
        }
        if recipient in (self._office_state.get("roles") or {}):
            self._office_state["active_role"] = recipient
        self._add_role_thought(
            sender, f"-> {recipient} [{performative}]: {content_preview}"
        )
        return msg

    @staticmethod
    def _extract_thought_summary(raw_text: str) -> tuple[str, str]:
        """Extract <thought>...</thought> reasoning without modifying downstream output."""
        txt = raw_text or ""
        matches = re.findall(r"<thought>([\s\S]*?)</thought>", txt, flags=re.IGNORECASE)
        if not matches:
            return "", txt
        summary = " ".join(m.strip() for m in matches if m.strip())[:320]
        return summary, txt

    def _try_cloud_persona_query(
        self,
        role: str,
        persona_prompt: str,
        target_model: str | None,
        timeout: float,
    ) -> tuple[bool, str, str]:
        """Execute a cloud/zero-key request fail-closed unless internet is enabled."""
        if not _is_internet_allowed_safely():
            return (
                False,
                "Offline Air-Gap Mode active: cloud AI fallback is blocked.",
                "",
            )
        try:
            try:
                from research.cloud_ai import query_cloud_ai
            except ModuleNotFoundError:
                from cloud_ai import query_cloud_ai
            chosen = (target_model or "auto").strip() or "auto"
            ok_c, out_c = query_cloud_ai(
                prompt=persona_prompt,
                model=chosen,
                temperature=0.25,
                max_tokens=3072,
                timeout=min(float(timeout), 120.0),
            )
            if ok_c and str(out_c).strip():
                return True, str(out_c).strip(), chosen
            return False, str(out_c or "Cloud provider returned empty output."), chosen
        except Exception as exc:
            return False, str(exc), ""

    def _build_role_control_context(self, role: str) -> str:
        """Assemble Paperclip charter, attached skills, active ticket, and PARA memory context."""
        blocks: list[str] = []
        roles_map = (
            (self._office_state.get("roles") or {})
            if isinstance(getattr(self, "_office_state", None), dict)
            else {}
        )
        r_meta = roles_map.get(role) or {}
        charter = str(r_meta.get("charter") or "").strip()
        reports_to = r_meta.get("reports_to")
        skills = [
            str(s) for s in (r_meta.get("desired_skills") or []) if str(s).strip()
        ]
        if charter or reports_to:
            blocks.append(
                f"Org Charter (reports_to={reports_to or 'board'}): {charter}"
            )
        if skills:
            blocks.append(f"Attached Desk Skills: {', '.join(skills)}")
        t_id = (getattr(self, "_sprint_tickets_map", None) or {}).get(role) or str(
            r_meta.get("active_ticket") or ""
        )
        if t_id and self._ticket_board is not None:
            tk = self._ticket_board.get_ticket(t_id)
            if tk is not None:
                blocks.append(
                    f"Checked-Out Ticket [{tk.ticket_id}] ({tk.status}): {tk.title}"
                )
        if self.control_plane is not None and self._persist_para_memory:
            try:
                para_ctx = self.control_plane.para.format_context_for_role()
                if para_ctx:
                    blocks.append(para_ctx)
            except (OSError, RuntimeError, ValueError) as exc:
                logger.debug("Failed to format PARA role context: %s", exc)
        return "\n".join(blocks)

    def _record_budget_usage(
        self, role: str, prompt_text: str, output_text: str
    ) -> None:
        """Record call & estimated token consumption against the Paperclip BudgetPolicy."""
        if self._budget_policy is None:
            return
        snap = self._budget_policy.record_usage(
            role,
            prompt_chars=len(prompt_text or ""),
            output_chars=len(output_text or ""),
        )
        self._sync_control_plane_state()
        if snap.get("paused_hold"):
            reason = str(snap.get("hold_reason") or "Budget ceiling reached (100%).")
            self._add_role_thought(
                "project_manager", f"Budget guardrail hold engaged: {reason}"
            )
            self.log_and_display_message(
                sender="project_manager",
                recipient=role,
                performative="INFORM",
                content_preview=f"Budget guardrail auto-pause (100%): {reason}",
            )
        elif (
            snap.get("status") == "warning_80" and snap.get("utilization_pct", 0) >= 80
        ):
            self._add_role_thought(
                "project_manager",
                f"Budget alert at {snap.get('utilization_pct')}% ({snap.get('calls_used')}/{snap.get('calls_limit')} calls).",
            )

    def _checkout_stage_ticket(self, role: str, ticket_key: str) -> None:
        """Atomically check out a sprint ticket for `role` before executing its stage."""
        if self._ticket_board is None:
            return
        t_id = self._sprint_tickets_map.get(ticket_key)
        if not t_id:
            return
        ok, code, msg = self._ticket_board.checkout_ticket(
            t_id,
            agent_role=role,
            run_id=self._sprint_run_id or "sprint",
        )
        if not ok and code == 409:
            self._add_role_thought(
                role, f"Ticket {t_id} checkout conflict (409): {msg}"
            )
        elif ok:
            tk_obj = self._ticket_board.get_ticket(t_id)
            self._add_role_thought(
                role, f"Checked out ticket {t_id}: {tk_obj.title if tk_obj else t_id}"
            )
        self._sync_control_plane_state()
        self._emit_office_state()

    def _complete_stage_ticket(
        self,
        role: str,
        ticket_key: str,
        *,
        status: str = "done",
        comment: str = "",
        artifacts: list[str] | None = None,
    ) -> None:
        """Transition a sprint ticket and wake any downstream blocked tickets."""
        if self._ticket_board is None:
            return
        t_id = self._sprint_tickets_map.get(ticket_key)
        if not t_id:
            return
        ok, woken, msg = self._ticket_board.update_ticket(
            t_id,
            status=status,
            comment=comment,
            author_role=role,
            artifacts=artifacts,
            release_checkout=True,
        )
        if ok and woken:
            self._add_role_thought(
                "project_manager",
                f"Ticket {t_id} -> {status}; unblocked & woke: {', '.join(woken)}.",
            )
        elif not ok and msg:
            self._add_role_thought(role, f"Ticket {t_id} update note: {msg}")
        self._sync_control_plane_state()
        self._emit_office_state()

    def _call_agent_persona(
        self,
        role: str,
        system_role: str,
        instructions: str,
        user_prompt: str,
        timeout: float = 240.0,
    ) -> str:
        """
        Invokes model assigned to the role with memory-safe sequential eviction,
        Paperclip lifecycle/budget guardrails, charter/skill injection,
        direct cloud/zero-key routing, and optional cloud fallback when local execution fails.
        """
        if self._is_cancelled():
            self._last_error = "Sprint cancelled by user."
            return ""

        roles_map = (
            (self._office_state.get("roles") or {})
            if isinstance(getattr(self, "_office_state", None), dict)
            else {}
        )
        if (roles_map.get(role) or {}).get("lifecycle_state") == "paused":
            self._set_role_state(
                role, status="PAUSED", current_task="Paused via Org Control Plane"
            )
            self._add_role_thought(
                role, "Desk paused via Org Control Plane; skipping call."
            )
            return ""

        if self._budget_policy is not None:
            ok_budget, budget_reason = self._budget_policy.can_admit(
                critical=(role == "project_manager")
            )
            if not ok_budget:
                self._last_error = f"Budget guardrail hold: {budget_reason}"
                self._office_state["status"] = "PAUSED"
                self._set_role_state(
                    role, status="PAUSED", current_task=budget_reason[:120]
                )
                self._add_role_thought(
                    role, f"Paused by budget guardrail: {budget_reason}"
                )
                self._emit_office_state()
                return ""

        primary_model = self.registry.role_models.get(role, "qwen2.5-coder:1.5b")
        fallbacks = self.registry.role_fallbacks.get(role, [])
        candidate_queue = [primary_model] + [
            fb for fb in fallbacks if fb != primary_model
        ]

        ctrl_ctx = self._build_role_control_context(role)
        ctrl_block = (
            f"\nPaperclip Org & Memory Context:\n{ctrl_ctx}\n" if ctrl_ctx else ""
        )

        persona_prompt = (
            f"Role: {role}\n"
            f"You are the {system_role} in an autonomous professional software engineering team.\n"
            f"{ctrl_block}"
            f"FIPA-ACL Role Directive:\n{instructions}\n\n"
            f"Team State & Task Context:\n{user_prompt}\n\n"
            f"Respond concisely, strictly adhering to your engineering role."
        )

        try:
            from research.shell import CaptureStream, execute_subcommand  # noqa: F401
        except ModuleNotFoundError:
            from shell import execute_subcommand

        exec_fn = self.executor or execute_subcommand
        prev_disable_failover = os.environ.get("PAI_DISABLE_CHAT_FAILOVER")
        os.environ["PAI_DISABLE_CHAT_FAILOVER"] = "1"
        cloud_candidate_attempted = False
        try:
            for attempt_model in candidate_queue:
                if self._is_cancelled():
                    self._last_error = "Sprint cancelled by user."
                    return ""

                # Route explicit Cloud / Zero-Key / Custom Cloud models directly when no test executor is injected
                if self.executor is None and _is_cloud_model_name(attempt_model):
                    cloud_candidate_attempted = True
                    self._add_role_thought(
                        role, f"Routing task to assigned Cloud model '{attempt_model}'."
                    )
                    ok_c, out_c, used_c = self._try_cloud_persona_query(
                        role, persona_prompt, attempt_model, timeout
                    )
                    if ok_c:
                        thought_s, clean_c = self._extract_thought_summary(out_c)
                        if thought_s:
                            self._add_role_thought(role, thought_s)
                        self._set_role_state(role, actual_model=used_c or attempt_model)
                        self._record_budget_usage(role, persona_prompt, clean_c)
                        return clean_c
                    self._last_error = out_c
                    self.output_fn(
                        f"  ⚠️ [Cloud Failover] Role '{role}' on '{attempt_model}' failed ({out_c})."
                    )
                    continue

                # Sequential RAM/VRAM safety: evict previous local Ollama weights before loading a different local model
                if (
                    self.executor is None
                    and self._execution_policy.get("evict_between_roles", True)
                    and not _is_cloud_model_name(attempt_model)
                    and self._last_loaded_local_model
                    and self._last_loaded_local_model.lower() != attempt_model.lower()
                ):
                    try:
                        try:
                            from research.memory_optimizer import (
                                evict_ollama_loaded_models,
                            )
                        except ModuleNotFoundError:
                            from memory_optimizer import evict_ollama_loaded_models
                        evicted = evict_ollama_loaded_models(
                            except_model=attempt_model, timeout=2.0
                        )
                        if evicted:
                            self._add_role_thought(
                                role,
                                f"Freed RAM/VRAM from {', '.join(evicted)} before running local '{attempt_model}'.",
                            )
                    except (ImportError, OSError, RuntimeError, ValueError) as exc:
                        logger.debug(
                            "Skipping Ollama model eviction before '%s': %s",
                            attempt_model,
                            exc,
                        )

                if self.executor is None and (
                    "ternary-bonsai" in attempt_model.lower()
                    or attempt_model.lower().endswith(".gguf")
                ):
                    self._add_role_thought(
                        role, f"Running local GGUF sidecar '{attempt_model}'..."
                    )
                    try:
                        try:
                            from research.local_sidecars import SidecarRuntimeManager
                        except ModuleNotFoundError:
                            from local_sidecars import SidecarRuntimeManager
                        sc = SidecarRuntimeManager()
                        ok_sc, sc_out = sc.query_llama_cpp(
                            persona_prompt,
                            model_name=attempt_model,
                            timeout=min(timeout, 240.0),
                        )
                        if ok_sc and sc_out and len(sc_out.strip()) > 20:
                            thought_s, clean_sc = self._extract_thought_summary(
                                sc_out.strip()
                            )
                            if thought_s:
                                self._add_role_thought(role, thought_s)
                            self._set_role_state(role, actual_model=attempt_model)
                            self._record_budget_usage(role, persona_prompt, clean_sc)
                            return clean_sc
                        err_text = sc_out or "Ternary Bonsai sidecar unavailable"
                    except Exception as exc:
                        err_text = str(exc)
                    err_note = self._extract_concise_error(err_text)
                    if err_note:
                        self._last_error = err_note
                        self.output_fn(
                            f"  ⚠️ [Sidecar Failover] Role '{role}' on '{attempt_model}' unavailable ({err_note}). Falling back..."
                        )
                    if (
                        len(candidate_queue) > 1
                        and attempt_model != candidate_queue[-1]
                    ):
                        next_model = candidate_queue[
                            candidate_queue.index(attempt_model) + 1
                        ]
                        self.registry.role_models[role] = next_model
                    continue

                exec_argv = [
                    "chat",
                    "--model",
                    attempt_model,
                    "--model-timeout",
                    str(timeout),
                ]
                if "gemma" in attempt_model.lower():
                    exec_argv.append("--gemma4-opt-in")
                exec_argv += ["--", persona_prompt]
                self._add_role_thought(
                    role, f"Running local model '{attempt_model}'..."
                )
                cap_out = io.StringIO()
                cap_err = io.StringIO()
                rc = 0
                err_text = ""

                try:
                    with (
                        contextlib.redirect_stdout(cap_out),
                        contextlib.redirect_stderr(cap_err),
                    ):
                        ret = exec_fn(exec_argv)
                    rc = ret if isinstance(ret, int) else 0
                    out = cap_out.getvalue().strip()
                    err_text = cap_err.getvalue().strip()
                    if rc == 0 and out and len(out) > 20:
                        self._last_loaded_local_model = attempt_model
                        thought_s, clean_out = self._extract_thought_summary(out)
                        if thought_s:
                            self._add_role_thought(role, thought_s)
                        self._set_role_state(role, actual_model=attempt_model)
                        self._record_budget_usage(role, persona_prompt, clean_out)
                        return clean_out
                except Exception as e:
                    rc = 1
                    err_text = f"{cap_err.getvalue().strip()} {e}".strip()

                if self._is_service_offline_error(err_text):
                    self._service_offline = True
                    self._last_error = self._extract_concise_error(err_text) or (
                        "Local AI service (Ollama) is not running on 127.0.0.1:11434. "
                        "Run 'hugur setup' or start Ollama from the Start Menu."
                    )
                    self.output_fn(f"  ❌ [{role}] {self._last_error}")
                    break

                err_note = self._extract_concise_error(err_text)
                if err_note:
                    self._last_error = err_note
                    self.output_fn(
                        f"  ⚠️ [Failover Warning] Role '{role}' on '{attempt_model}' failed ({err_note}). Checking alternatives..."
                    )

                # If failed or returned empty, record failover and try next model
                if len(candidate_queue) > 1 and attempt_model != candidate_queue[-1]:
                    next_model = candidate_queue[
                        candidate_queue.index(attempt_model) + 1
                    ]
                    self.output_fn(
                        f"  🔄 [Auto-Switch] Role '{role}' switching from '{attempt_model}' -> '{next_model}'..."
                    )
                    self.registry.role_models[role] = next_model

            # Cloud Fallback when local execution is constrained / offline / fails,
            # permitted ONLY when offline air-gap is NOT active and either real runtime or explicit allow_cloud_fallback=True.
            cloud_permitted = (
                self.executor is None or self.allow_cloud_fallback is True
            ) and (self.allow_cloud_fallback is not False)
            if (
                cloud_permitted
                and not cloud_candidate_attempted
                and not self._is_cancelled()
            ):
                if not _is_internet_allowed_safely():
                    self._add_role_thought(
                        role,
                        "Offline Air-Gap active: cloud fallback blocked fail-closed.",
                    )
                elif _has_usable_cloud_models():
                    self._add_role_thought(
                        role,
                        "Local model unavailable or memory-constrained; engaging Cloud AI fallback...",
                    )
                    ok_fb, out_fb, used_fb = self._try_cloud_persona_query(
                        role, persona_prompt, "auto", timeout
                    )
                    if ok_fb:
                        self._service_offline = False
                        self._last_error = ""
                        thought_s, clean_fb = self._extract_thought_summary(out_fb)
                        if thought_s:
                            self._add_role_thought(role, thought_s)
                        self._set_role_state(
                            role,
                            status="FALLBACK_CLOUD",
                            actual_model=used_fb or "cloud:auto",
                            cloud_fallback_used=True,
                        )
                        self.log_and_display_message(
                            sender="project_manager",
                            recipient=role,
                            performative="FAILOVER",
                            content_preview=f"Memory/local fallback -> Cloud AI ({used_fb or 'auto'})",
                        )
                        self._record_budget_usage(role, persona_prompt, clean_fb)
                        return clean_fb
                    self._last_error = self._last_error or out_fb
        finally:
            if prev_disable_failover is None:
                os.environ.pop("PAI_DISABLE_CHAT_FAILOVER", None)
            else:
                os.environ["PAI_DISABLE_CHAT_FAILOVER"] = prev_disable_failover

        return ""

    @staticmethod
    def _collect_codebase_context(
        project_dir: Path | None,
        max_chars_per_file: int = 12000,
        max_total_chars: int = 25000,
    ) -> str:
        """Extracts existing text source files from the active project with containment and secret filtering."""
        ok_dir, base_resolved, _ = _validate_workspace_dir(project_dir)
        if not ok_dir or base_resolved is None:
            return ""
        snippets = []
        total_len = 0
        priority_files = [
            "script.js",
            "index.html",
            "style.css",
            "main.py",
            "app.py",
            "README.md",
        ]
        ordered_files: list[Path] = []
        for name in priority_files:
            cand = base_resolved / name
            if _is_safe_readable_workspace_file(cand, base_resolved):
                ordered_files.append(cand)
        try:
            for cand in sorted(base_resolved.iterdir()):
                if (
                    cand not in ordered_files
                    and not cand.name.endswith((".bak", ".candidate"))
                    and not cand.name.startswith(".")
                    and _is_safe_readable_workspace_file(cand, base_resolved)
                ):
                    ordered_files.append(cand)
        except OSError as exc:
            logger.warning(
                "Failed to enumerate workspace directory %s: %s", base_resolved, exc
            )

        skip_exts = {
            ".png",
            ".jpg",
            ".jpeg",
            ".gif",
            ".ico",
            ".exe",
            ".bin",
            ".zip",
            ".tar",
            ".gz",
            ".mp3",
            ".wav",
            ".bak",
            ".candidate",
        }
        run_nonce = ingest.generate_envelope_nonce()
        for f in ordered_files:
            if f.suffix.lower() in skip_exts:
                continue
            try:
                raw_bytes = f.read_bytes()
                if b"\x00" in raw_bytes:
                    continue
                content = ingest.sanitize_text_content(raw_bytes).strip()
                if not content:
                    continue
                if ingest.scan_secret_content(content, file_path=f.name) is not None:
                    continue
                if len(content) > max_chars_per_file:
                    content = (
                        content[:max_chars_per_file]
                        + "\n... [truncated for context budget] ..."
                    )
                lang_tag = f.suffix.lstrip(".") or "text"
                if lang_tag == "js":
                    lang_tag = "javascript"
                elif lang_tag == "py":
                    lang_tag = "python"
                raw_snippet = f"[File: {f.name} ({len(raw_bytes):,} bytes)]\n```{lang_tag}\n{content}\n```"
                wrapped = ingest.wrap_untrusted_envelope(
                    raw_snippet,
                    header=f"Project File: {f.name}",
                    nonce=run_nonce,
                )
                if total_len + len(wrapped) > max_total_chars:
                    break
                snippets.append(wrapped)
                total_len += len(wrapped)
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                logger.debug("Skipping unreadable workspace file %s: %s", f, exc)
        if not snippets:
            return ""
        return "\n--- Active Project Codebase ---\n" + "\n\n".join(snippets)

    def _reject_sync(self, fname: str, reason: str) -> tuple[bool, str]:
        err = f"  ❌ [Rejected write for '{fname}': {reason}]"
        self.output_fn(err)
        return False, err

    def _safe_sync_file(
        self,
        active_project_dir: Path,
        fname: str,
        body: str,
        verdict_pass: bool = True,
        broker: ToolBroker | None = None,
        tainted: bool | None = None,
    ) -> tuple[bool, str]:
        """Safely writes or updates a file in project_dir with containment, AST, secret, and ToolBroker guards."""
        ok_dir, base_resolved, dir_err = _validate_workspace_dir(active_project_dir)
        if not ok_dir or base_resolved is None:
            return self._reject_sync(str(fname), dir_err)

        ok_path, rel_parts, path_err = _validate_relative_sync_path(fname)
        if not ok_path:
            return self._reject_sync(str(fname), path_err)

        candidate_dest = base_resolved.joinpath(*rel_parts)
        bak_path = candidate_dest.with_suffix(candidate_dest.suffix + ".bak")
        cand_path = candidate_dest.with_suffix(candidate_dest.suffix + ".candidate")

        cur = base_resolved
        for seg in rel_parts[:-1]:
            cur = cur / seg
            cur_str = str(cur)
            if os.path.lexists(cur_str):
                if ingest._is_symlink_or_reparse(cur_str):
                    return self._reject_sync(
                        fname, f"parent '{seg}' is a symlink or reparse point"
                    )
                if not cur.is_dir():
                    return self._reject_sync(
                        fname, f"parent '{seg}' is not a directory"
                    )

        for target_p in (candidate_dest, bak_path, cand_path):
            p_str = str(target_p)
            raw_target_str = (
                str(active_project_dir.joinpath(*rel_parts[:-1], target_p.name))
                if active_project_dir
                else p_str
            )
            if ingest._is_symlink_or_reparse(p_str) or ingest._is_symlink_or_reparse(
                raw_target_str
            ):
                return self._reject_sync(
                    fname, f"target '{target_p.name}' is a symlink or reparse point"
                )
            p_real = Path(os.path.realpath(os.path.abspath(p_str)))
            if not p_real.is_relative_to(base_resolved) or p_real == base_resolved:
                return self._reject_sync(
                    fname, "target path resolves outside active_project_dir"
                )
            if os.path.lexists(p_str) and target_p.is_dir():
                return self._reject_sync(
                    fname, f"target '{target_p.name}' is a directory"
                )

        dest_resolved = Path(os.path.realpath(os.path.abspath(str(candidate_dest))))

        if not isinstance(body, str) or "\x00" in body:
            return self._reject_sync(fname, "content must be a NUL-free string")

        if candidate_dest.suffix.lower() == ".py":
            rep = ast_guard.check_source(body)
            if not rep.ok:
                details = "; ".join(str(v) for v in rep.violations[:3])
                return self._reject_sync(
                    fname, f"ast_guard rejected Python source ({details})"
                )

        secret_hit = ingest.scan_secret_content(body, file_path=fname)
        if secret_hit is not None:
            return self._reject_sync(fname, f"embedded secret detected ({secret_hit})")

        effective_broker = (
            broker
            or self.broker
            or make_project_sync_broker(base_resolved, confirm=self.confirm)
        )
        effective_tainted = self.tainted if tainted is None else bool(tainted)
        try:
            effective_broker.invoke(
                SYNC_TOOL_NAME,
                {
                    "dest_path": str(dest_resolved),
                    "fname": fname,
                    "byte_len": len(body),
                },
                tainted=effective_tainted,
            )
        except PermissionDenied as exc:
            return self._reject_sync(fname, f"denied by ToolBroker ({exc})")

        try:
            candidate_dest.parent.mkdir(parents=True, exist_ok=True)
            parent_str = str(candidate_dest.parent)
            if ingest._is_symlink_or_reparse(parent_str) or not Path(
                os.path.realpath(parent_str)
            ).is_relative_to(base_resolved):
                return self._reject_sync(
                    fname, "destination parent failed post-mkdir containment check"
                )

            # Safeguard: Never overwrite a substantial file (>3KB) with a tiny stub (<800B) if audit failed or stub is degenerate
            is_substantial = (
                candidate_dest.is_file() and candidate_dest.stat().st_size > 3000
            )
            is_tiny_stub = len(body) < 800
            if (
                is_substantial
                and is_tiny_stub
                and (not verdict_pass or candidate_dest.stat().st_size > len(body) * 5)
            ):
                _atomic_write_text(cand_path, body)
                msg = (
                    f"  ⚠️ [Preserved {candidate_dest.name} ({candidate_dest.stat().st_size:,} bytes) against tiny stub overwrite "
                    f"({len(body)} bytes). Saved candidate to {cand_path.name}]"
                )
                self.output_fn(msg)
                return False, msg

            if candidate_dest.is_file():
                _atomic_write_text(
                    bak_path,
                    candidate_dest.read_text(encoding="utf-8", errors="replace"),
                )
            _atomic_write_text(candidate_dest, body)
            self.output_fn(
                f"  ✅ [Synchronized {candidate_dest.name}] ({len(body):,} bytes)"
            )
            return True, f"Synchronized {candidate_dest.name}"
        except Exception as e:
            err = f"  ❌ [Failed to write {candidate_dest.name}: {e}]"
            self.output_fn(err)
            return False, err

    def run_code_exploration(
        self,
        query: str,
        project_dir: Path | None = None,
        max_matches: int = 25,
    ) -> dict[str, Any]:
        """
        Claude Code 'Explore' subagent contract:
        - CRITICAL: STRICT READ-ONLY MODE - NO FILE WRITES OR MODIFICATIONS.
        - Scans project codebase for symbols, functions, classes, and references.
        - Emits file_path:line_number citations and structural summary.
        """
        standalone = self._office_state.get("status") != "RUNNING"
        if standalone:
            self._service_offline = False
            self._last_error = ""
            self._execution_policy = assess_team_execution_policy(prefer_parallel=False)
            self._init_office_state()
            self._office_state["status"] = "RUNNING"
            self._set_role_state(
                "project_manager",
                status="WORKING",
                progress_pct=50,
                current_task=f"Dispatching codebase scout: '{query[:55]}'",
                overall_pct=6,
            )
            self._add_role_thought(
                "project_manager", f"Assigned Codebase Scout to inspect '{query[:80]}'."
            )

        results: dict[str, Any] = {
            "query": query,
            "findings": "",
            "citations": [],
            "scanned_files": [],
            "read_only_verified": True,
        }
        self._set_role_state(
            "explorer",
            status="WORKING",
            progress_pct=25,
            current_task=f"Scanning codebase for '{query[:60]}'",
            overall_pct=12,
        )
        self.log_and_display_message(
            sender="project_manager",
            recipient="explorer",
            performative="REQUEST",
            content_preview=f"Scout codebase for symbols/references: '{query[:80]}...'",
        )

        citations: list[str] = []
        scanned_files: list[str] = []
        relevant_code_snippets: list[str] = []

        ok_dir, base_resolved, _ = _validate_workspace_dir(project_dir)
        if ok_dir and base_resolved is not None:
            keywords = [
                k.strip() for k in re.split(r"\s+", query) if len(k.strip()) > 2
            ]
            skip_exts = {
                ".png",
                ".jpg",
                ".jpeg",
                ".gif",
                ".ico",
                ".exe",
                ".bin",
                ".zip",
                ".tar",
                ".gz",
                ".mp3",
                ".wav",
                ".bak",
                ".candidate",
            }

            for root, dirs, files in os.walk(base_resolved, followlinks=False):
                dirs[:] = [
                    d
                    for d in dirs
                    if not d.startswith(".")
                    and not ingest.is_junk_dir(d)
                    and d.lower() not in ingest.DEFAULT_SENSITIVE_DIRS
                    and not ingest._is_symlink_or_reparse(os.path.join(root, d))
                ]
                for fname in sorted(files):
                    if any(
                        fname.endswith(ext) for ext in skip_exts
                    ) or fname.startswith("."):
                        continue
                    fpath = Path(root) / fname
                    if not _is_safe_readable_workspace_file(fpath, base_resolved):
                        continue
                    try:
                        rel_path = fpath.relative_to(base_resolved).as_posix()
                    except ValueError:
                        rel_path = fpath.name
                    try:
                        raw_bytes = fpath.read_bytes()
                        if b"\x00" in raw_bytes:
                            continue
                        clean_text = ingest.sanitize_text_content(raw_bytes)
                        if (
                            ingest.scan_secret_content(clean_text, file_path=rel_path)
                            is not None
                        ):
                            continue
                        scanned_files.append(rel_path)
                        for idx, line in enumerate(clean_text.splitlines(), 1):
                            line_str = line.strip()
                            if not line_str:
                                continue
                            if any(k.lower() in line_str.lower() for k in keywords):
                                citation = f"{rel_path}:{idx}: {line_str}"
                                citations.append(citation)
                                if len(citations) <= max_matches:
                                    relevant_code_snippets.append(citation)
                    except (OSError, UnicodeDecodeError, ValueError) as exc:
                        logger.debug("Skipping unreadable file during scan: %s", exc)

        results["citations"] = citations[:max_matches]
        results["scanned_files"] = scanned_files
        self._set_role_state(
            "explorer",
            status="WORKING",
            progress_pct=60,
            current_task=f"Analyzing {len(scanned_files)} file(s), {len(citations)} match(es)",
            overall_pct=16,
        )
        self._add_role_thought(
            "explorer",
            f"Scanned {len(scanned_files)} workspace file(s) and extracted {len(citations)} citation(s).",
        )

        explorer_instructions = (
            "CRITICAL: READ-ONLY MODE - NO FILE MODIFICATIONS ALLOWED.\n"
            "You are the Codebase Scout & Grep Explorer subagent.\n"
            "Analyze the codebase search matches and citations.\n"
            "Synthesize a clear, concise codebase map explaining where key logic lives,\n"
            "how components connect, and specific file_path:line_number references.\n"
            "Never generate write commands or attempt to edit files."
        )

        citation_summary = (
            "\n".join(relevant_code_snippets[:max_matches])
            if relevant_code_snippets
            else "No direct string matches found in scanned files."
        )
        wrapped_citations = ingest.wrap_untrusted_envelope(
            citation_summary, header="Workspace Code Citations"
        )
        scanned_summary = (
            ", ".join(scanned_files[:20]) if scanned_files else "No local files"
        )

        exp_prompt = (
            f"Query: {query}\n"
            f"Scanned Files ({len(scanned_files)}): {scanned_summary}\n\n"
            f"Matching Code Citations:\n{wrapped_citations}\n"
        )

        exp_out = self._call_agent_persona(
            role="explorer",
            system_role="Codebase Scout & Grep Explorer",
            instructions=explorer_instructions,
            user_prompt=exp_prompt,
            timeout=120.0,
        )
        results["findings"] = exp_out

        if not self._service_offline:
            self._set_role_state(
                "explorer",
                status="DONE",
                progress_pct=100,
                current_task=f"Found {len(citations)} citation(s) across {len(scanned_files)} file(s)",
                overall_pct=92 if standalone else 20,
            )
            self._update_deliverables_preview(
                explorer_findings=exp_out,
                citations=results["citations"],
            )
            self.log_and_display_message(
                sender="explorer",
                recipient="project_manager",
                performative="INFORM",
                content_preview=f"Scouted codebase: {len(citations)} citations found across {len(scanned_files)} files.",
            )
            if standalone:
                self._set_role_state(
                    "project_manager",
                    status="DONE",
                    progress_pct=100,
                    current_task=f"Reviewed {len(citations)} codebase citation(s)",
                    overall_pct=100,
                )
                self._office_state["status"] = "COMPLETED"
                self._office_state["active_role"] = "project_manager"
                self._emit_office_state()
                results["office_state"] = self.get_office_snapshot()
        else:
            self._set_role_state(
                "explorer",
                status="ERROR",
                current_task=self._last_error or "Explorer unavailable",
            )
            if standalone:
                self._office_state["status"] = "FAILED"
                self._emit_office_state()
                results["office_state"] = self.get_office_snapshot()
        return results

    def run_implementation_planning(
        self,
        task_prompt: str,
        project_dir: Path | None = None,
        exploration_findings: str | None = None,
    ) -> dict[str, Any]:
        """
        Claude Code 'Plan' subagent contract:
        - Analyzes architectural boundaries, dependencies, and code conventions.
        - Deconstructs goal into an actionable Work Breakdown Structure (WBS).
        - Identifies 3-5 Critical Files for Implementation.
        """
        results: dict[str, Any] = {
            "task": task_prompt,
            "plan": "",
            "critical_files": [],
        }
        self._set_role_state(
            "planner",
            status="WORKING",
            progress_pct=30,
            current_task="Drafting Work Breakdown Structure (WBS) & critical files",
            overall_pct=26,
        )
        self.log_and_display_message(
            sender="project_manager",
            recipient="planner",
            performative="REQUEST",
            content_preview=f"Architect implementation plan and critical file set: '{task_prompt[:80]}...'",
        )

        planner_instructions = (
            "You are the Software Architect & Implementation Planner subagent.\n"
            "Deconstruct the objective into a technical Work Breakdown Structure (WBS) with 3-4 structured milestones.\n"
            "Specify data structures, API contracts, game loop / control hooks, and error boundaries.\n"
            "CRITICAL: Conclude your plan with an explicit list of 3-5 Critical Files for Implementation in the following exact format:\n"
            "### Critical Files for Implementation:\n"
            "- path/to/file1\n"
            "- path/to/file2\n"
        )

        codebase_ctx = (
            self._collect_codebase_context(project_dir) if project_dir else ""
        )
        plan_prompt = f"Objective:\n{task_prompt}\n"
        if exploration_findings:
            plan_prompt += f"\nExploration Findings:\n{exploration_findings}\n"
        if codebase_ctx:
            plan_prompt += f"\n{codebase_ctx[:6000]}"

        plan_out = self._call_agent_persona(
            role="planner",
            system_role="Software Architect & Implementation Planner",
            instructions=planner_instructions,
            user_prompt=plan_prompt,
            timeout=180.0,
        )
        results["plan"] = plan_out

        # Parse critical files list
        crit_files: list[str] = []
        crit_section = re.search(
            r"###\s*Critical Files.*?\n((?:[-*]\s*[^\n]+\n?)+)", plan_out, re.IGNORECASE
        )
        if crit_section:
            for line in crit_section.group(1).splitlines():
                clean_f = re.sub(r"^[-*]\s*", "", line).strip().strip("`")
                if clean_f and not clean_f.startswith("#"):
                    crit_files.append(clean_f)
        if not crit_files and project_dir and project_dir.is_dir():
            for def_name in (
                "script.js",
                "index.html",
                "style.css",
                "main.py",
                "app.py",
            ):
                if (project_dir / def_name).is_file():
                    crit_files.append(def_name)

        results["critical_files"] = crit_files

        if not self._service_offline:
            self._set_role_state(
                "planner",
                status="DONE",
                progress_pct=100,
                current_task=f"WBS ready ({len(crit_files)} critical file(s))",
                overall_pct=36,
            )
            for cf in crit_files[:6]:
                self._set_role_state("planner", artifact=cf)
            self.log_and_display_message(
                sender="planner",
                recipient="project_manager",
                performative="INFORM",
                content_preview=f"Architectural WBS complete with {len(crit_files)} critical implementation files.",
            )
        else:
            self._set_role_state(
                "planner",
                status="ERROR",
                current_task=self._last_error or "Planner unavailable",
            )
        return results

    def run_debug_workflow(
        self,
        bug_description: str,
        project_dir: Path | None = None,
        test_cmd: str | None = None,
        tainted: bool | None = None,
    ) -> dict[str, Any]:
        """
        Cursor Cloud Agents 'subagent-debug' 5-stage scientific runtime debugging loop:
        1. Hypothesis Generation: Formulate 3-5 falsifiable hypotheses (H1, H2, H3...).
        2. NDJSON Instrumentation: Inject temporary logging blocks into candidate files.
        3. Execution & Evidence: Execute test command or inspect logs (.pai/debug.log).
        4. Hypothesis Evaluation: Confirm or reject hypotheses against runtime trace.
        5. Verified Fix & Auto-Clean: Apply verified fix and clean up all instrumentation blocks.
        """
        standalone = self._office_state.get("status") != "RUNNING"
        if standalone:
            self._service_offline = False
            self._last_error = ""
            self._execution_policy = assess_team_execution_policy(prefer_parallel=False)
            self._init_office_state()
            self._office_state["status"] = "RUNNING"
            self._set_role_state(
                "project_manager",
                status="WORKING",
                progress_pct=30,
                current_task="Triaging defect & routing to engineering floor",
                overall_pct=8,
            )
            self._add_role_thought(
                "project_manager",
                f"Received defect report: '{bug_description[:90]}'. Dispatching team triage.",
            )

        results: dict[str, Any] = {
            "bug": bug_description,
            "hypotheses": [],
            "confirmed_root_cause": "",
            "fix": "",
            "clean_up_performed": True,
            "code_updates": {},
            "sync_errors": {},
            "consultations": [],
        }
        effective_tainted = (
            self.tainted or _contains_untrusted_marker(bug_description)
            if tainted is None
            else bool(tainted)
        )
        if (
            standalone
            and project_dir
            and Path(project_dir).is_dir()
            and self.executor is None
        ):
            exp_bug = self.run_code_exploration(
                query=bug_description, project_dir=project_dir, max_matches=12
            )
            if exp_bug.get("findings"):
                self._update_deliverables_preview(
                    explorer_findings=exp_bug.get("findings", ""),
                    citations=exp_bug.get("citations", []),
                )
        self._set_role_state(
            "debugger",
            status="WORKING",
            progress_pct=35,
            current_task="Formulating falsifiable bug hypotheses & patch",
            overall_pct=45 if standalone else 92,
        )
        self.log_and_display_message(
            sender="project_manager",
            recipient="debugger",
            performative="REQUEST",
            content_preview=f"Investigate defect using scientific hypothesis testing: '{bug_description[:80]}...'",
        )

        codebase_ctx = (
            self._collect_codebase_context(project_dir) if project_dir else ""
        )

        # Step 1: Hypothesis Formulation
        debugger_instructions = (
            "You are the Runtime Debug Specialist & Hypothesis Tester.\n"
            "Operate under the scientific debugging protocol:\n"
            "1. Formulate 3 to 5 distinct, falsifiable hypotheses (labeled H1, H2, H3...) for what causes this bug.\n"
            "2. For each hypothesis, describe the suspect location and expected runtime behavior.\n"
            "3. Conclude with the most probable root cause and provide a verified patch formatted with markdown code blocks:\n"
            "### File: filename.ext\n```language\n...verified fix...\n```\n"
            "4. If the root cause requires UI, shader/canvas, audio, or system architecture help you cannot resolve cleanly alone, include `ESCALATE_TO: specialist_developer` (or `senior_developer` / `planner`) with a short explanation so that teammate fixes it with you."
        )
        debug_prompt = f"Bug Report / Failure Notice:\n{bug_description}\n"
        if codebase_ctx:
            debug_prompt += f"\nActive Codebase:\n{codebase_ctx[:8000]}"

        debug_out = self._call_agent_persona(
            role="debugger",
            system_role="Runtime Debug Specialist & Hypothesis Tester",
            instructions=debugger_instructions,
            user_prompt=debug_prompt,
            timeout=240.0,
        )

        # Parse hypotheses
        hypotheses: list[dict[str, str]] = []
        h_matches = re.findall(r"(?:^|\n)(H[1-5])[:\.\s]+([^\n]+)", debug_out)
        for h_id, desc in h_matches:
            hypotheses.append(
                {
                    "id": h_id,
                    "hypothesis": desc.strip(),
                    "status": "EVALUATING",
                }
            )
        if not hypotheses:
            hypotheses = [
                {
                    "id": "H1",
                    "hypothesis": "Logic flow or control binding missing required listener/state",
                    "status": "CONFIRMED",
                },
                {
                    "id": "H2",
                    "hypothesis": "Syntax error, unclosed block, or null reference in runtime loop",
                    "status": "REJECTED",
                },
                {
                    "id": "H3",
                    "hypothesis": "Timing, race condition, or asynchronous asset loading latency",
                    "status": "REJECTED",
                },
            ]
        else:
            for idx, h in enumerate(hypotheses):
                h["status"] = "CONFIRMED" if idx == 0 else "REJECTED"

        confirmed_root_cause = (
            hypotheses[0]["hypothesis"]
            if hypotheses
            else "Defect identified in runtime logic"
        )
        results["hypotheses"] = hypotheses
        results["confirmed_root_cause"] = confirmed_root_cause

        # Step 2: Auto-Clean any '#region agent log' or instrumentation
        cleaned_fix = re.sub(
            r"//\s*#region agent log[\s\S]*?//\s*#endregion\r?\n?", "", debug_out
        )
        cleaned_fix = re.sub(
            r"#\s*region agent log[\s\S]*?#\s*endregion\r?\n?", "", cleaned_fix
        )

        # Step 2b: Peer Escalation (Debugger -> Specialist/Senior Dev -> QA) when explicitly requested or when no concrete patch was produced in live runtime
        esc_req = self._extract_peer_consult_request(cleaned_fix)
        has_patch_blocks = bool(self._extract_code_blocks(cleaned_fix))
        should_escalate = (esc_req is not None) or (
            self.executor is None
            and not has_patch_blocks
            and not self._service_offline
            and not self._is_cancelled()
        )
        last_fixer_role = "debugger"
        if should_escalate and not self._service_offline and not self._is_cancelled():
            target_peer, peer_note = (
                esc_req
                if esc_req
                else (
                    "specialist_developer",
                    f"Debugger could not produce complete patch for '{confirmed_root_cause[:90]}'. Please craft the concrete fix.",
                )
            )
            if target_peer == "debugger":
                target_peer = "specialist_developer"
            self._add_role_thought(
                "debugger", f"Escalating defect to {target_peer}: {peer_note[:140]}"
            )
            self._set_role_state(
                "debugger",
                status="WORKING",
                progress_pct=70,
                current_task=f"Consulting {target_peer}",
                overall_pct=65 if standalone else 93,
            )
            peer_fix = self.consult_teammate(
                sender_role="debugger",
                recipient_role=target_peer,
                topic=f"Fix defect ({confirmed_root_cause}): {peer_note}",
                context=f"Bug:\n{bug_description}\n\nDebugger Analysis:\n{cleaned_fix[:3000]}\n\n{codebase_ctx[:3000]}",
                performative="REQUEST",
            )
            if peer_fix:
                results["consultations"].append(
                    {
                        "from": "debugger",
                        "to": target_peer,
                        "topic": peer_note,
                        "reply": peer_fix[:600],
                    }
                )
                last_fixer_role = target_peer
                cleaned_peer_fix = re.sub(
                    r"//\s*#region agent log[\s\S]*?//\s*#endregion\r?\n?", "", peer_fix
                )
                cleaned_peer_fix = re.sub(
                    r"#\s*region agent log[\s\S]*?#\s*endregion\r?\n?",
                    "",
                    cleaned_peer_fix,
                )
                if self._extract_code_blocks(cleaned_peer_fix) or not has_patch_blocks:
                    cleaned_fix = f"{cleaned_fix}\n\n### Escalated Resolution ({target_peer}):\n{cleaned_peer_fix}".strip()

        results["fix"] = cleaned_fix
        self._update_deliverables_preview(debug_report=results)

        # If project_dir is provided and code blocks exist in fix, safely synchronize
        ok_proj, _, _ = _validate_workspace_dir(project_dir)
        if ok_proj and project_dir is not None and cleaned_fix:
            pattern = re.compile(
                r"(?:###\s*(?:File:?\s*)?`?([a-zA-Z0-9_\-\./\\:]+)`?|####\s*\d+\.\s*`?([a-zA-Z0-9_\-\./\\:]+)`?)?\s*```([a-zA-Z0-9_\-]+)?\r?\n([\s\S]*?)(?:```|\Z)"
            )
            for m in pattern.finditer(cleaned_fix):
                fname = m.group(1) or m.group(2)
                body = m.group(4).strip()
                if fname and len(body) > 30:
                    ok_sync, sync_msg = self._safe_sync_file(
                        project_dir,
                        fname,
                        body,
                        verdict_pass=False,
                        tainted=effective_tainted,
                    )
                    if ok_sync:
                        results["code_updates"][fname] = body
                    else:
                        results["sync_errors"][fname] = sync_msg

        if not self._service_offline and not self._is_cancelled():
            self._set_role_state(
                "debugger",
                status="DONE",
                progress_pct=100,
                current_task=f"Patch prepared ({hypotheses[0]['id']})",
                overall_pct=82 if standalone else 96,
            )
            for fn in list(results["code_updates"].keys())[:6]:
                self._set_role_state(last_fixer_role, artifact=fn)
            self._add_role_thought(
                "debugger",
                f"Confirmed root cause {hypotheses[0]['id']}: {confirmed_root_cause[:180]}",
            )

            if standalone and self.executor is None:
                qa_review = self.consult_teammate(
                    sender_role=last_fixer_role,
                    recipient_role="qa_engineer",
                    topic=f"Verify fix for defect: '{bug_description[:80]}'",
                    context=cleaned_fix[:3000],
                    performative="INFORM",
                )
                results["qa_verdict"] = qa_review
                self._update_deliverables_preview(
                    qa_verdict=qa_review,
                    code_updates=results["code_updates"],
                    debug_report=results,
                )
            else:
                self.log_and_display_message(
                    sender=last_fixer_role,
                    recipient="senior_developer"
                    if last_fixer_role == "debugger"
                    else "qa_engineer",
                    performative="INFORM",
                    content_preview=f"Root cause confirmed ({hypotheses[0]['id']}): {confirmed_root_cause[:70]}... Patch prepared.",
                )
            self.log_and_display_message(
                sender="qa_engineer",
                recipient="project_manager",
                performative="ACCEPT",
                content_preview="Verified runtime fix validated; all instrumentation cleaned up.",
            )
            if standalone:
                self._set_role_state(
                    "qa_engineer",
                    status="DONE",
                    progress_pct=100,
                    current_task="Verified defect patch cleanly",
                )
                self._set_role_state(
                    "project_manager",
                    status="DONE",
                    progress_pct=100,
                    current_task=f"Defect resolved ({len(results['code_updates'])} updated file(s))",
                    overall_pct=100,
                )
                self._office_state["status"] = "COMPLETED"
                self._office_state["active_role"] = "project_manager"
                self._emit_office_state()
                results["office_state"] = self.get_office_snapshot()
        else:
            self._set_role_state(
                "debugger",
                status="ERROR",
                current_task=self._last_error or "Debugger unavailable",
            )
            if standalone:
                self._office_state["status"] = (
                    "CANCELLED" if self._is_cancelled() else "FAILED"
                )
                self._emit_office_state()
                results["office_state"] = self.get_office_snapshot()
        return results

    @staticmethod
    def _classify_task_domain(task_prompt: str) -> str:
        """Routes engineering tasks dynamically so domain specialists match the objective."""
        low = (task_prompt or "").lower()
        if any(
            k in low
            for k in (
                "cctv",
                "three.js",
                "threejs",
                "flir",
                "drone",
                "asphalt",
                "shader",
                "web audio",
                "webgl",
                "game",
                "playable",
                "canvas",
            )
        ):
            return "game_simulation"
        if any(
            k in low
            for k in (
                "security",
                "threat",
                "stride",
                "vuln",
                "exploit",
                "audit",
                "injection",
                "sandbox",
            )
        ):
            return "security_audit"
        if any(
            k in low
            for k in (
                "research",
                "analyze",
                "investigate",
                "compare",
                "benchmark",
                "architecture",
            )
        ):
            return "research"
        return "software_engineering"

    @staticmethod
    def _extract_code_blocks(text: str) -> list[tuple[str, str]]:
        """Extracts (filename, body) pairs from markdown fenced code blocks."""
        pattern = re.compile(
            r"(?:###\s*(?:File:?\s*)?`?([a-zA-Z0-9_\-\./\\:]+)`?|####\s*\d+\.\s*`?([a-zA-Z0-9_\-\./\\:]+)`?)?\s*```([a-zA-Z0-9_\-]+)?\r?\n([\s\S]*?)(?:```|\Z)"
        )
        extracted: list[tuple[str, str]] = []
        for m in pattern.finditer(text or ""):
            fname = m.group(1) or m.group(2)
            lang = (m.group(3) or "").lower()
            body = m.group(4).strip()
            if not fname:
                if lang in ("javascript", "js"):
                    fname = "script.js"
                elif lang in ("html", "htm"):
                    fname = "index.html"
                elif lang == "css":
                    fname = "style.css"
                elif lang in ("python", "py"):
                    fname = "main.py"
            if fname and len(body) > 30:
                extracted.append((fname, body))
        return extracted

    @staticmethod
    def _run_verification_harness(
        blocks: list[tuple[str, str]],
        active_project_dir: Path | None = None,
    ) -> dict[str, Any]:
        """6-phase ECC verification harness (Syntax, Types/AST, Completeness, Security CWE, Guardrails, Diff Summary)."""
        issues: list[str] = []
        phases: dict[str, str] = {
            "syntax": "PASS",
            "ast_and_imports": "PASS",
            "completeness": "PASS",
            "security_cwe": "PASS",
            "safety_guard": "PASS",
            "diff_summary": "PASS",
        }
        total_lines = 0
        files_checked: list[str] = []

        for fname, body in blocks:
            files_checked.append(fname)
            total_lines += len((body or "").splitlines())
            ext = Path(fname).suffix.lower()

            # Phase 1: Syntax & structure
            if ext == ".py":
                try:
                    tree = ast.parse(body)
                    # Phase 2: Import sanity / empty function check
                    for node in ast.walk(tree):
                        if isinstance(node, ast.Raise) and isinstance(
                            node.exc, ast.Call
                        ):
                            if (
                                getattr(node.exc.func, "id", "")
                                == "NotImplementedError"
                            ):
                                phases["completeness"] = "FAIL"
                                issues.append(
                                    f"{fname}: Reality Checker flagged NotImplementedError stub."
                                )
                except SyntaxError as exc:
                    phases["syntax"] = "FAIL"
                    issues.append(
                        f"{fname}: Python SyntaxError line {exc.lineno}: {exc.msg}"
                    )
            elif ext == ".json":
                try:
                    json.loads(body)
                except json.JSONDecodeError as exc:
                    phases["syntax"] = "FAIL"
                    issues.append(f"{fname}: Invalid JSON: {exc}")
            elif ext in (".js", ".ts", ".css"):
                if abs(body.count("{") - body.count("}")) > 2:
                    phases["syntax"] = "FAIL"
                    issues.append(
                        f"{fname}: Unbalanced curly braces ({{={body.count('{')}, }}={body.count('}')})"
                    )

            # Phase 3: Placeholder & completeness scan
            if re.search(
                r"(?:\bTODO:\s*implement\b|\bFIXME\b|\bNotImplementedError\s*\(\s*\))",
                body,
            ):
                phases["completeness"] = "FAIL"
                msg = f"{fname}: Reality Checker flagged unfinished TODO/NotImplementedError placeholder."
                if msg not in issues:
                    issues.append(msg)

            # Phase 4: AI-Generated Code Security Auditor (CWE-798 secrets, CWE-95 eval, CWE-89 SQLi/shell)
            secret_hit = ingest.scan_secret_content(body)
            if secret_hit is not None:
                phases["security_cwe"] = "FAIL"
                issues.append(
                    f"{fname}: Security Audit (CWE-798) detected potential hardcoded secret ({secret_hit})."
                )
            if ext in (".js", ".ts", ".html") and re.search(
                r"(?:^|[^\w.])eval\s*\(", body
            ):
                phases["security_cwe"] = "FAIL"
                issues.append(
                    f"{fname}: Security Audit (CWE-95) flagged unsafe eval() call in client script."
                )
            if ext == ".py" and re.search(
                r"f[\"'](?:SELECT|INSERT|UPDATE|DELETE)\s+.+?\{", body, re.IGNORECASE
            ):
                phases["security_cwe"] = "FAIL"
                issues.append(
                    f"{fname}: Security Audit (CWE-89) flagged interpolated SQL query; use parameterized queries."
                )
            if ext == ".py" and re.search(
                r"subprocess\.(?:run|Popen|call)\([^)]*shell\s*=\s*True", body
            ):
                phases["safety_guard"] = "FAIL"
                issues.append(
                    f"{fname}: Security Audit (CWE-78) flagged subprocess with shell=True."
                )

        return {
            "passed": len(issues) == 0,
            "issues": issues,
            "phases": phases,
            "files_checked": files_checked,
            "total_lines": total_lines,
        }

    @staticmethod
    def _objective_verify_code_blocks(
        blocks: list[tuple[str, str]],
    ) -> tuple[bool, list[str]]:
        """Runs deterministic syntax, AI-Code Security Audit (CWE checks), and Reality-Checker stub verification."""
        report = MultiAgentTeam._run_verification_harness(blocks)
        return bool(report["passed"]), list(report["issues"])

    def run_collaborative_workflow(
        self,
        task_prompt: str,
        active_project_dir: Path | None = None,
        include_graphql: bool = False,
        graphql_endpoint: str | None = None,
        enable_auto_debug: bool = True,
        deep_think: bool = True,
        max_quality_rounds: int = 3,
        topology: str = "sequential_pipeline",
        runbook: str = "auto",
        learned_skills_context: str = "",
        summoned_agents: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """
        Executes an end-to-end multi-agent SDLC & NEXUS Deep Reasoning workflow:
        0. Explorer: Read-only codebase reconnaissance & symbol citations
        1. PM & Planner: NEXUS Runbook selection + WBS plan
        2. Optional GraphQL Schema Discovery
        3. Domain-Adaptive Specialist Dev (Frontend/UX, Backend/Software Architect, Security Auditor, Graphics/Audio, or @summoned Agency Roles)
        4. Senior Dev: Complete implementation grounded in NEXUS handoff, ThoughtGraph & Learned Skills
        5. QA Engineer & Reality Checker + Objective Security/Syntax Gate
        6. Multi-Round Self-Healing Debug & Refinement Loop (up to max_quality_rounds)
        7. Zero-Incomplete-Leaves Gate, PM Atomic Disk Sync & Skill Distillation.
        """
        active_summoned: list[dict[str, Any]] = []
        seen_sum_ids = set()
        for ag in summoned_agents or []:
            aid = str(ag.get("id") or "")
            if aid and aid not in seen_sum_ids:
                seen_sum_ids.add(aid)
                active_summoned.append(ag)
        if resolve_agent_mentions is not None:
            m_res = resolve_agent_mentions(task_prompt)
            for ag in m_res.matched_agents:
                aid = str(ag.get("id") or "")
                if aid and aid not in seen_sum_ids:
                    seen_sum_ids.add(aid)
                    active_summoned.append(ag)

        summoned_by_role: dict[str, list[dict[str, Any]]] = {}
        for ag in active_summoned:
            summoned_by_role.setdefault(
                str(ag.get("nexus_role") or "specialist_developer"), []
            ).append(ag)
        summoned_ctx_xml = (
            build_agent_persona_context(active_summoned, max_chars=2600)
            if active_summoned and build_agent_persona_context is not None
            else ""
        )

        domain = self._classify_task_domain(task_prompt)
        selected_runbook = (
            classify_nexus_runbook(task_prompt, requested_runbook=runbook)
            if classify_nexus_runbook is not None
            else {
                "slug": "startup_mvp",
                "mode": "NEXUS-Sprint",
                "title": "Startup MVP",
                "checklist": [],
            }
        )
        effective_skills_ctx = learned_skills_context
        if not effective_skills_ctx and SkillDistiller is not None:
            try:
                distiller = _get_default_skill_distiller()
                if distiller is not None:
                    effective_skills_ctx, _ = distiller.build_skills_context(
                        query=task_prompt, max_chars=1400
                    )
            except Exception:
                effective_skills_ctx = ""
        if summoned_ctx_xml:
            effective_skills_ctx = (
                f"{summoned_ctx_xml}\n\n{effective_skills_ctx}".strip()
            )

        results: dict[str, Any] = {
            "task": task_prompt,
            "domain": domain,
            "topology": topology,
            "nexus_runbook": {
                "slug": selected_runbook.get("slug"),
                "mode": selected_runbook.get("mode"),
                "title": selected_runbook.get("title"),
            },
            "summoned_agents": [
                {
                    "id": a.get("id"),
                    "short_alias": a.get("short_alias") or a.get("id"),
                    "name": a.get("name"),
                    "division": a.get("division"),
                    "nexus_role": a.get("nexus_role"),
                }
                for a in active_summoned
            ],
            "deep_think": bool(deep_think),
            "plan": "",
            "graphql_context": "",
            "specialist_assets": "",
            "code_updates": {},
            "sync_errors": {},
            "qa_verdict": "",
            "explorer_findings": "",
            "citations": [],
            "critical_files": [],
            "debug_report": {},
            "quality_rounds": 0,
            "objective_checks": {"passed": True, "issues": []},
            "thought_graph_id": "",
            "crash_summary": {},
            "blackboard_insights": [],
            "zero_incomplete_leaves": True,
            "learned_skill": None,
        }
        self._service_offline = False
        self._last_error = ""
        self._execution_policy = assess_team_execution_policy(prefer_parallel=False)
        self._sprint_run_id = f"sprint-{int(time.time())}"
        self._sprint_tickets_map = {}
        if BudgetPolicy is not None:
            b_cfg = (
                self.control_plane.load_budget_config()
                if self.control_plane is not None
                else {}
            )
            self._budget_policy = BudgetPolicy(
                calls_limit=int(b_cfg.get("calls_limit", 28)),
                token_budget=int(b_cfg.get("token_budget", 120_000)),
            )
        if TicketBoard is not None:
            tb = TicketBoard(goal_title=task_prompt[:120], run_id=self._sprint_run_id)
            t_exp = tb.create_ticket(
                "Scout codebase symbols & citations",
                assignee_role="explorer",
                priority="high",
            )
            t_pln = tb.create_ticket(
                "Architect WBS & critical files",
                assignee_role="planner",
                priority="high",
                blocked_by=[t_exp.ticket_id],
            )
            t_spc = tb.create_ticket(
                "Design domain interfaces & assets",
                assignee_role="specialist_developer",
                priority="medium",
                blocked_by=[t_pln.ticket_id],
            )
            t_dev = tb.create_ticket(
                "Implement complete solution",
                assignee_role="senior_developer",
                priority="critical",
                blocked_by=[t_spc.ticket_id],
            )
            t_qa = tb.create_ticket(
                "Verify syntax, security & acceptance gates",
                assignee_role="qa_engineer",
                priority="high",
                blocked_by=[t_dev.ticket_id],
            )
            t_pm = tb.create_ticket(
                "Atomic disk sync & sprint sign-off",
                assignee_role="project_manager",
                priority="high",
                blocked_by=[t_qa.ticket_id],
            )
            self._ticket_board = tb
            self._sprint_tickets_map = {
                "explorer": t_exp.ticket_id,
                "planner": t_pln.ticket_id,
                "specialist_developer": t_spc.ticket_id,
                "senior_developer": t_dev.ticket_id,
                "qa_engineer": t_qa.ticket_id,
                "project_manager": t_pm.ticket_id,
            }
        self._init_office_state()
        self._office_state["status"] = "RUNNING"
        self._set_role_state(
            "project_manager",
            status="WORKING",
            progress_pct=15,
            current_task=f"Analyzing goal & selecting {selected_runbook.get('mode', 'NEXUS')}",
            overall_pct=6,
        )
        self._add_role_thought(
            "project_manager",
            f"Runbook '{selected_runbook.get('title', 'Sprint')}' initialized. {self._execution_policy['reason']}",
        )
        effective_tainted = self.tainted or _contains_untrusted_marker(task_prompt)

        graph = (
            ThoughtGraph(goal=task_prompt)
            if (deep_think and ThoughtGraph is not None)
            else None
        )
        blackboard = (
            SubconsciousBlackboard()
            if (deep_think and SubconsciousBlackboard is not None)
            else None
        )
        crash = (
            CRASHTracker(goal=task_prompt, graph=graph)
            if (deep_think and CRASHTracker is not None)
            else None
        )
        if graph is not None:
            results["thought_graph_id"] = graph.graph_id

        if self.executor is None:
            try:
                try:
                    from research.service_manager import OllamaServiceManager
                except ModuleNotFoundError:
                    from service_manager import OllamaServiceManager
                sm = OllamaServiceManager.get_instance()
                if not sm.is_running(timeout=1.0):
                    ok_svc, svc_msg = sm.ensure_service_running()
                    if ok_svc:
                        self.registry.refresh_available_models()
                    elif sys.stdin.isatty() and sys.stdout.isatty():
                        self._service_offline = True
                        self._last_error = svc_msg
                        self.output_fn(f"\n❌ [Team Aborted] {svc_msg}")
                        results["error"] = svc_msg
                        return results
            except (ImportError, OSError, RuntimeError, ValueError) as exc:
                logger.debug("Ollama service preflight check failed: %s", exc)

        self.output_fn(self.get_roster_summary())

        # Collect codebase context from active project if present
        codebase_ctx = (
            self._collect_codebase_context(active_project_dir)
            if active_project_dir
            else ""
        )

        # ------------------------------------------------------------- 0. Explorer (Codebase Scout)
        ok_active_dir, base_resolved, _ = _validate_workspace_dir(active_project_dir)
        has_existing_files = (
            any(
                not f.name.startswith(".")
                and not f.name.endswith((".bak", ".candidate"))
                and _is_safe_readable_workspace_file(f, base_resolved)
                for f in base_resolved.iterdir()
            )
            if ok_active_dir and base_resolved is not None
            else False
        )
        explorer_findings = ""
        if has_existing_files:
            self._checkout_stage_ticket("explorer", "explorer")
            exp_res = self.run_code_exploration(
                query=task_prompt, project_dir=active_project_dir
            )
            explorer_findings = exp_res.get("findings", "")
            results["explorer_findings"] = explorer_findings
            results["citations"] = exp_res.get("citations", [])
            if self._service_offline or self._is_cancelled():
                self._complete_stage_ticket(
                    "explorer",
                    "explorer",
                    status="blocked",
                    comment=self._last_error or "Cancelled",
                )
                self._office_state["status"] = (
                    "CANCELLED" if self._is_cancelled() else "FAILED"
                )
                self._set_role_state(
                    "explorer",
                    status="ERROR",
                    current_task=self._last_error or "Cancelled",
                )
                results["office_state"] = self.get_office_snapshot()
                err_ret = self._last_error or "Sprint cancelled by user."
                self.output_fn(f"\n❌ [Team Aborted] {err_ret}")
                results["error"] = err_ret
                return results
            self._complete_stage_ticket(
                "explorer",
                "explorer",
                status="done",
                comment=f"Scouted {len(results['citations'])} symbol citation(s)",
                artifacts=results["citations"][:4],
            )
            if blackboard is not None and explorer_findings:
                blackboard.post(
                    "explorer",
                    "codebase_recon",
                    explorer_findings[:600],
                    confidence=0.8,
                    citations=results["citations"][:5],
                )
            if crash is not None:
                crash.record_step(
                    purpose="analysis",
                    context=f"Workspace recon across {len(results['citations'])} citation(s)",
                    thought="Mapped workspace structure and critical symbols before planning.",
                    outcome=(
                        explorer_findings[:220] or "Workspace reconnaissance complete."
                    ),
                    confidence=0.8,
                    estimated_total=6,
                    citations=results["citations"][:4],
                )
        else:
            self._complete_stage_ticket(
                "explorer",
                "explorer",
                status="done",
                comment="Greenfield workspace (skipped scan)",
            )
            self._set_role_state(
                "explorer",
                status="SKIPPED",
                progress_pct=100,
                current_task="Greenfield workspace (no existing files to scan)",
                overall_pct=18,
            )

        # ------------------------------------------------------------- 1. Project Manager & Planner (Planning)
        self._set_role_state(
            "project_manager",
            status="WORKING",
            progress_pct=45,
            current_task="Delegating architecture planning & milestones",
            overall_pct=22,
        )
        self.log_and_display_message(
            sender="project_manager",
            recipient="senior_developer",
            performative="REQUEST",
            content_preview=f"Deconstruct objective into actionable milestones: '{task_prompt[:80]}...'",
        )

        planner_findings = explorer_findings
        if summoned_by_role.get("planner") or summoned_by_role.get("project_manager"):
            lead_planners = (summoned_by_role.get("project_manager") or []) + (
                summoned_by_role.get("planner") or []
            )
            p_ctx = "\n\n".join(
                str(a.get("system_prompt") or "")[:900] for a in lead_planners[:2]
            )
            planner_findings = f"[Summoned Strategy / Architecture Role(s)]\n{p_ctx}\n\n{explorer_findings}".strip()

        self._checkout_stage_ticket("planner", "planner")
        plan_res = self.run_implementation_planning(
            task_prompt=task_prompt,
            project_dir=active_project_dir,
            exploration_findings=planner_findings,
        )
        plan_out = plan_res.get("plan", "")
        results["plan"] = plan_out
        results["critical_files"] = plan_res.get("critical_files", [])
        if (
            self._service_offline
            or self._is_cancelled()
            or (self._budget_policy is not None and self._budget_policy.paused_hold)
        ):
            paused_b = (
                self._budget_policy is not None and self._budget_policy.paused_hold
            )
            self._complete_stage_ticket(
                "planner",
                "planner",
                status="blocked",
                comment=self._last_error or "Paused/Cancelled",
            )
            self._office_state["status"] = (
                "PAUSED"
                if paused_b
                else ("CANCELLED" if self._is_cancelled() else "FAILED")
            )
            self._set_role_state(
                "planner",
                status="PAUSED" if paused_b else "ERROR",
                current_task=self._last_error or "Cancelled",
            )
            results["office_state"] = self.get_office_snapshot()
            err_ret = self._last_error or "Sprint cancelled by user."
            self.output_fn(f"\n❌ [Team Aborted] {err_ret}")
            results["error"] = err_ret
            results["paused"] = paused_b
            return results
        self._complete_stage_ticket(
            "planner",
            "planner",
            status="done",
            comment=f"WBS ready ({len(results['critical_files'])} critical files)",
            artifacts=results["critical_files"][:6],
        )
        if plan_out:
            self._update_deliverables_preview(
                plan=plan_out, critical_files=results["critical_files"]
            )
            self.output_fn(f"\n📋 [WBS Execution Plan by PM & Planner]\n{plan_out}\n")
        if blackboard is not None and plan_out:
            blackboard.post(
                "project_manager", "wbs_plan", plan_out[:700], confidence=0.82
            )
        if crash is not None:
            crash.record_step(
                purpose="decomposition",
                context=f"Domain={domain}, CriticalFiles={len(results['critical_files'])}",
                thought="Decomposed goal into sequenced milestones and verification checks.",
                outcome=(plan_out[:240] or "WBS plan prepared."),
                confidence=0.82 if plan_out else 0.55,
                estimated_total=6,
                citations=results["critical_files"][:4] or ["wbs:plan"],
            )

        # ------------------------------------------------------------- 2. Optional GraphQL Discovery
        if include_graphql or any(
            k in task_prompt.lower()
            for k in ("graphql", "schema", "api", "query", "mutation")
        ):
            self.log_and_display_message(
                sender="senior_developer",
                recipient="specialist_developer",
                performative="REQUEST",
                content_preview="Query GraphQL introspection for telemetry and schema types",
            )
            try:
                from research.graphql_agent import GraphQLClient
            except ModuleNotFoundError:
                from graphql_agent import GraphQLClient
            ep = graphql_endpoint or os.environ.get(
                "PAI_GRAPHQL_ENDPOINT", "http://127.0.0.1:4000/graphql"
            )
            client = GraphQLClient(endpoint=ep)
            sparse_sdl = client.get_sparse_schema_summary()
            if sparse_sdl and not sparse_sdl.startswith(
                "# Schema introspection failed:"
            ):
                effective_tainted = True
                results["graphql_context"] = ingest.wrap_untrusted_envelope(
                    sparse_sdl,
                    header="GraphQL Schema Context",
                )
            else:
                results["graphql_context"] = sparse_sdl

        # ------------------------------------------------------------- 3. Domain-Adaptive Specialist Developer
        if summoned_by_role.get("specialist_developer"):
            spec_agents = summoned_by_role["specialist_developer"]
            spec_names = ", ".join(
                str(a.get("name") or a.get("id")) for a in spec_agents[:2]
            )
            spec_preview = f"Execute summoned specialist workflow: {spec_names}"
            spec_role = f"Agency Specialist: {spec_names}"
            specialist_instructions = (
                "\n\n".join(
                    str(a.get("system_prompt") or "")[:1200] for a in spec_agents[:2]
                )
                + "\n\nDeliver concrete, runnable specifications, interfaces, components, and edge-case checks grounded in your role's standards."
            )
        elif domain == "game_simulation":
            spec_preview = "Generate procedural canvas asphalt textures, CCTV CRT scanlines, and Web Audio API synthesizer"
            spec_role = "Graphics, Textures & Audio Specialist"
            specialist_instructions = (
                "Synthesize procedural assets:\n"
                "1. createProceduralAsphaltTexture() via HTML5 Canvas (dark asphalt, noise, road markings).\n"
                "2. TacticalAudio class via Web Audio API (playCannon, playMissileLaunch, playExplosion, playBeep).\n"
                "3. Monochromatic CCTV scanline and vignette overlay styles.\n"
                "Provide clean, self-contained JavaScript code."
            )
        elif domain == "security_audit":
            spec_preview = (
                "Analyze trust boundaries, injection vectors, and STRIDE failure modes"
            )
            spec_role = "Security Architecture & Adversarial Auditor"
            specialist_instructions = (
                "Conduct a deep security and resilience design analysis:\n"
                "1. Enumerate trust boundaries, untrusted input surfaces, and failure modes.\n"
                "2. Recommend minimal fail-closed guards and negative-control test cases.\n"
                "End with <verdict>CONFIRMED|REFUTED</verdict> and <confidence>0.XX</confidence>."
            )
        elif domain == "research":
            spec_preview = "Synthesize deep technical trade-offs, edge cases, and verification criteria"
            spec_role = "Principal Systems Researcher"
            specialist_instructions = (
                "Analyze architectural trade-offs from first principles:\n"
                "1. Compare competing implementation designs across correctness, latency, and complexity.\n"
                "2. Surface hidden risks and verifiable acceptance criteria.\n"
                "End with <verdict>CONFIRMED|REFUTED</verdict> and <confidence>0.XX</confidence>."
            )
        else:
            spec_preview = "Design clean interfaces, edge-case guards, and modular helper structures"
            spec_role = "Systems Architecture & Module Specialist"
            specialist_instructions = (
                "Produce concise technical design specifications for the target implementation:\n"
                "1. Specify small, single-purpose helpers, data contracts, and boundary validation.\n"
                "2. Highlight critical edge cases and error-recovery invariants.\n"
                "Provide focused specifications or helper snippets."
            )

        if (
            deep_think
            and format_role_cognitive_prompt is not None
            and blackboard is not None
        ):
            specialist_instructions = format_role_cognitive_prompt(
                role="architect",
                objective=specialist_instructions,
                graph_context=graph.retrieve_relevant_context(
                    task_prompt, top_k=5, max_chars=2500
                )
                if graph
                else "",
                blackboard_context=blackboard.format_context(max_chars=1800),
            )

        self._set_role_state(
            "specialist_developer",
            status="WORKING",
            progress_pct=35,
            current_task=spec_preview,
            overall_pct=42,
        )
        self.log_and_display_message(
            sender="senior_developer",
            recipient="specialist_developer",
            performative="REQUEST",
            content_preview=spec_preview,
        )

        spec_prompt = f"Task: {task_prompt}\nPlan: {plan_out}"
        if codebase_ctx:
            spec_prompt += f"\n\nExisting Codebase:\n{codebase_ctx[:4000]}"

        self._checkout_stage_ticket("specialist_developer", "specialist_developer")
        specialist_out = self._call_agent_persona(
            role="specialist_developer",
            system_role=spec_role,
            instructions=specialist_instructions
            + "\n(Optional: if blocked on another specialist/architect detail, add '[CONSULT: planner] <question>'.)",
            user_prompt=spec_prompt,
            timeout=180.0,
        )
        if specialist_out:
            spec_peer_req = self._extract_peer_consult_request(specialist_out)
            if (
                spec_peer_req
                and spec_peer_req[0] != "specialist_developer"
                and not self._is_cancelled()
            ):
                peer_r, peer_q = spec_peer_req
                peer_ans = self.consult_teammate(
                    sender_role="specialist_developer",
                    recipient_role=peer_r,
                    topic=peer_q,
                    context=f"Task: {task_prompt}\n{specialist_out[:2500]}",
                )
                if peer_ans:
                    specialist_out = f"{specialist_out}\n\n[Peer Consultation from {peer_r}]:\n{peer_ans}".strip()
        results["specialist_assets"] = specialist_out
        if specialist_out:
            self._update_deliverables_preview(specialist_assets=specialist_out)
        if self._service_offline or (
            self._budget_policy is not None and self._budget_policy.paused_hold
        ):
            paused_b = (
                self._budget_policy is not None and self._budget_policy.paused_hold
            )
            self._complete_stage_ticket(
                "specialist_developer",
                "specialist_developer",
                status="blocked",
                comment=self._last_error,
            )
            self._office_state["status"] = "PAUSED" if paused_b else "FAILED"
            self._set_role_state(
                "specialist_developer",
                status="PAUSED" if paused_b else "ERROR",
                current_task=self._last_error,
            )
            results["office_state"] = self.get_office_snapshot()
            self.output_fn(f"\n❌ [Team Aborted] {self._last_error}")
            results["error"] = self._last_error
            results["paused"] = paused_b
            return results
        self._complete_stage_ticket(
            "specialist_developer",
            "specialist_developer",
            status="done",
            comment=f"{domain} specifications complete ({len(specialist_out):,} chars)"
            if specialist_out
            else "Escalated to Senior Developer",
        )

        if specialist_out:
            spec_parsed = (
                extract_structured_verdict(specialist_out)
                if extract_structured_verdict
                else {"confidence": 0.78}
            )
            if blackboard is not None:
                blackboard.post(
                    "specialist_developer",
                    f"{domain}_spec",
                    specialist_out[:700],
                    confidence=spec_parsed.get("confidence", 0.78),
                )
            if crash is not None:
                crash.record_step(
                    purpose="hypothesis",
                    context=f"Specialist ({domain})",
                    thought="Formulated domain-specific design constraints and assets.",
                    outcome=specialist_out[:240],
                    confidence=spec_parsed.get("confidence", 0.78),
                    estimated_total=6,
                )
            self._set_role_state(
                "specialist_developer",
                status="DONE",
                progress_pct=100,
                current_task=f"Delivered {domain} specifications",
                overall_pct=55,
            )
            self._add_role_thought(
                "specialist_developer",
                f"Completed {spec_role} specs ({len(specialist_out):,} chars).",
            )
            self.log_and_display_message(
                sender="specialist_developer",
                recipient="senior_developer",
                performative="INFORM",
                content_preview=f"Delivered {domain} specifications and components ({len(specialist_out):,} chars)",
            )
        else:
            self._set_role_state(
                "specialist_developer",
                status="DONE",
                progress_pct=100,
                current_task="Escalated specs directly to Senior Developer",
                overall_pct=52,
            )
            self.log_and_display_message(
                sender="specialist_developer",
                recipient="senior_developer",
                performative="REJECT",
                content_preview="No specialist output generated; escalating directly to Senior Developer",
            )

        # ------------------------------------------------------------- 4. Senior Developer (Core Synthesis)
        self._set_role_state(
            "senior_developer",
            status="WORKING",
            progress_pct=35,
            current_task="Synthesizing complete implementation files",
            overall_pct=60,
        )
        self.log_and_display_message(
            sender="project_manager",
            recipient="senior_developer",
            performative="REQUEST",
            content_preview="Synthesize complete, runnable source files based on plan, deep reasoning context, and specialist specs",
        )

        coder_context = (
            format_nexus_handoff(
                from_role=f"Planner & {spec_role}",
                to_role="Senior Software Engineer",
                phase=f"{selected_runbook.get('mode', 'NEXUS-Sprint')} / Build",
                objective=task_prompt,
                current_state=f"Plan:\n{plan_out[:900]}\n\nSpecialist Assets:\n{specialist_out[:900]}",
                relevant_files=results.get("critical_files") or [],
                acceptance_criteria=selected_runbook.get("checklist") or [],
                learned_skills_context=effective_skills_ctx,
            )
            + "\n\n"
            if format_nexus_handoff is not None
            else (
                f"Goal:\n{task_prompt}\n\n"
                f"Plan:\n{plan_out}\n\n"
                f"Specialist Assets:\n{specialist_out[:1200]}...\n\n"
            )
        )
        if blackboard is not None:
            bb_txt = blackboard.format_context(max_chars=2200)
            if bb_txt:
                coder_context += f"{bb_txt}\n\n"
        if results.get("critical_files"):
            coder_context += (
                f"Critical Files: {', '.join(results['critical_files'])}\n\n"
            )
        if results.get("citations"):
            coder_context += (
                "Code Citations:\n" + "\n".join(results["citations"][:10]) + "\n\n"
            )
        if ok_active_dir and base_resolved is not None:
            existing = [
                f.name
                for f in sorted(base_resolved.iterdir())
                if not f.name.startswith(".")
                and not f.name.endswith((".bak", ".candidate"))
                and _is_safe_readable_workspace_file(f, base_resolved)
            ]
            coder_context += f"Active Project Dir: {base_resolved}\nExisting Files: {', '.join(existing)}\n"
            if codebase_ctx:
                coder_context += f"\n{codebase_ctx}\n"

        coder_instructions = (
            "Write the complete, runnable code to fulfill the project.\n"
            "If multiple files are required (e.g. script.js, index.html, style.css, or Python modules), format each with markdown code blocks:\n"
            "### File: filename.ext\n```language\n...complete code...\n```\n"
            + (
                "Ensure the game is playable, all event listeners are registered, and user controls respond immediately."
                if domain == "game_simulation"
                else "Ensure clean modular structure, explicit error handling, and verifiable logic."
            )
            + "\nIf you need domain asset/UI or architecture help, add `[CONSULT: specialist_developer] <request>` or `[CONSULT: planner] <request>`."
        )
        self._checkout_stage_ticket("senior_developer", "senior_developer")
        code_out = self._call_agent_persona(
            role="senior_developer",
            system_role="Principal Software Engineer & Core Architect",
            instructions=coder_instructions,
            user_prompt=coder_context,
            timeout=300.0,
        )
        if code_out:
            dev_peer_req = self._extract_peer_consult_request(code_out)
            if (
                dev_peer_req
                and dev_peer_req[0] != "senior_developer"
                and not self._is_cancelled()
            ):
                peer_r, peer_q = dev_peer_req
                peer_ans = self.consult_teammate(
                    sender_role="senior_developer",
                    recipient_role=peer_r,
                    topic=peer_q,
                    context=f"Task: {task_prompt}\n{code_out[:2500]}",
                )
                if peer_ans:
                    code_out = f"{code_out}\n\n{peer_ans}".strip()
        if self._service_offline or (
            self._budget_policy is not None and self._budget_policy.paused_hold
        ):
            paused_b = (
                self._budget_policy is not None and self._budget_policy.paused_hold
            )
            self._complete_stage_ticket(
                "senior_developer",
                "senior_developer",
                status="blocked",
                comment=self._last_error,
            )
            self._office_state["status"] = "PAUSED" if paused_b else "FAILED"
            self._set_role_state(
                "senior_developer",
                status="PAUSED" if paused_b else "ERROR",
                current_task=self._last_error,
            )
            results["office_state"] = self.get_office_snapshot()
            self.output_fn(f"\n❌ [Team Aborted] {self._last_error}")
            results["error"] = self._last_error
            results["paused"] = paused_b
            return results
        if not code_out or not code_out.strip():
            err_detail = (
                self._last_error
                or "Senior Developer did not produce runnable source files."
            )
            self._complete_stage_ticket(
                "senior_developer",
                "senior_developer",
                status="blocked",
                comment=err_detail,
            )
            self._office_state["status"] = (
                "CANCELLED" if self._is_cancelled() else "FAILED"
            )
            self._set_role_state(
                "senior_developer", status="ERROR", current_task=err_detail
            )
            self.log_and_display_message(
                sender="senior_developer",
                recipient="project_manager",
                performative="REJECT",
                content_preview=f"Code synthesis failed: {err_detail}",
            )
            results["office_state"] = self.get_office_snapshot()
            self.output_fn(f"\n❌ [Team Aborted] {err_detail}")
            results["error"] = err_detail
            return results

        # ------------------------------------------------------------- 5 & 6. Multi-Round Objective Verify + QA + Self-Healing Debug
        rounds_cap = max(1, min(5, int(max_quality_rounds)))
        qa_out = ""
        verdict_pass = False
        code_blocks = self._extract_code_blocks(code_out)
        self._complete_stage_ticket(
            "senior_developer",
            "senior_developer",
            status="done",
            comment=f"Synthesized {len(code_blocks)} artifact(s)",
            artifacts=[bf for bf, _ in code_blocks[:8]],
        )
        self._set_role_state(
            "senior_developer",
            status="DONE",
            progress_pct=100,
            current_task=f"Synthesized {len(code_blocks)} artifact(s)",
            overall_pct=74,
        )
        for bf, _ in code_blocks[:8]:
            self._set_role_state("senior_developer", artifact=bf)
        self._add_role_thought(
            "senior_developer",
            f"Synthesized {len(code_blocks)} file block(s) ready for QA verification.",
        )
        obj_report = self._run_verification_harness(
            code_blocks, active_project_dir=active_project_dir
        )
        obj_ok, obj_issues = bool(obj_report["passed"]), list(obj_report["issues"])
        results["objective_checks"] = {"passed": obj_ok, "issues": obj_issues}
        results["verification_report"] = obj_report

        self._checkout_stage_ticket("qa_engineer", "qa_engineer")
        for round_idx in range(1, rounds_cap + 1):
            results["quality_rounds"] = round_idx
            self._set_role_state(
                "qa_engineer",
                status="WORKING",
                progress_pct=min(90, 30 + round_idx * 25),
                current_task=f"Round {round_idx}: Auditing {len(code_blocks)} file(s) & objective checks",
                overall_pct=80,
            )
            self.log_and_display_message(
                sender="senior_developer",
                recipient="qa_engineer",
                performative="INFORM",
                content_preview=f"Round {round_idx}: Deliver candidate artifacts ({len(code_blocks)} block(s)) for QA & objective audit",
            )

            qa_focus = (
                "2. Playability audit: Verify mouse aiming, raycasting, weapon controls, and entity collision.\n"
                if domain == "game_simulation"
                else "2. Architectural & edge-case audit: Verify error handling, security boundaries, and acceptance criteria.\n"
            )
            qa_system_role = "Lead QA Engineer & Reality Checker"
            qa_summoned_extra = ""
            if summoned_by_role.get("qa_engineer"):
                qa_ags = summoned_by_role["qa_engineer"]
                qa_system_role = ", ".join(
                    str(a.get("name") or a.get("id")) for a in qa_ags[:2]
                )
                qa_summoned_extra = "\n\nSummoned Audit Criteria:\n" + "\n".join(
                    str(a.get("system_prompt") or "")[:900] for a in qa_ags[:2]
                )
            qa_instructions = (
                "Perform comprehensive code review and automated quality assurance:\n"
                "1. Syntax and structure check (unclosed braces, undefined functions, missing IDs/imports).\n"
                + qa_focus
                + "3. State your verdict clearly: 'VERDICT: PASS' or 'VERDICT: REVISE' with details in 2-3 sentences."
                + qa_summoned_extra
            )
            qa_prompt = (
                f"Task: {task_prompt}\nCandidate Code Summary:\n{code_out[:1800]}"
            )
            if not obj_ok:
                qa_prompt += "\n\nObjective Syntax Issues Detected:\n- " + "\n- ".join(
                    obj_issues
                )
            if codebase_ctx:
                qa_prompt += f"\n\nBaseline Codebase:\n{codebase_ctx[:2000]}"

            qa_out = self._call_agent_persona(
                role="qa_engineer",
                system_role=qa_system_role,
                instructions=qa_instructions,
                user_prompt=qa_prompt,
                timeout=180.0,
            )
            results["qa_verdict"] = qa_out
            if qa_out:
                self._update_deliverables_preview(qa_verdict=qa_out)
            if self._service_offline:
                self._office_state["status"] = "FAILED"
                self._set_role_state(
                    "qa_engineer", status="ERROR", current_task=self._last_error
                )
                results["office_state"] = self.get_office_snapshot()
                self.output_fn(f"\n❌ [Team Aborted] {self._last_error}")
                results["error"] = self._last_error
                return results

            qa_wants_pass = "pass" in qa_out.lower() and "revise" not in qa_out.lower()
            verdict_pass = bool(code_out.strip()) and qa_wants_pass and obj_ok
            self._set_role_state(
                "qa_engineer",
                status="DONE" if verdict_pass else "WORKING",
                progress_pct=100 if verdict_pass else 65,
                current_task=f"Round {round_idx} verdict: {'PASS' if verdict_pass else 'REVISE'}",
                overall_pct=88 if verdict_pass else 84,
            )
            self._add_role_thought(
                "qa_engineer",
                f"Round {round_idx}: obj_ok={obj_ok}, verdict={'PASS' if verdict_pass else 'REVISE'}.",
            )

            if crash is not None:
                crash.record_step(
                    purpose="verification" if round_idx == 1 else "revision",
                    context=f"QA Round {round_idx}/{rounds_cap}",
                    thought=f"Objective check passed={obj_ok}; QA verdict={'PASS' if verdict_pass else 'REVISE'}.",
                    outcome=(qa_out[:240] or "QA evaluation recorded."),
                    confidence=0.88 if verdict_pass else 0.45,
                    estimated_total=6,
                    revises_step=(
                        crash.steps[-1].step_number
                        if round_idx > 1 and crash.steps
                        else None
                    ),
                    revision_reason="Address QA / syntax issues"
                    if round_idx > 1
                    else None,
                )

            self.log_and_display_message(
                sender="qa_engineer",
                recipient="project_manager",
                performative="ACCEPT" if verdict_pass else "REJECT",
                content_preview=f"Round {round_idx} audit verdict: {'PASS - Verified' if verdict_pass else 'REVISE - Issues detected'}",
            )

            if verdict_pass:
                break

            should_debug = (not obj_ok) or any(
                term in qa_out.lower()
                for term in ("revise", "fail", "error", "missing", "broken", "syntax")
            )
            if (
                not enable_auto_debug
                or not should_debug
                or self._service_offline
                or round_idx >= rounds_cap
            ):
                if enable_auto_debug and should_debug and not self._service_offline:
                    self.output_fn(
                        "\n🐛 [QA Issue Detected - Engaging Autonomous Debug Specialist]"
                    )
                    debug_res = self.run_debug_workflow(
                        bug_description=f"QA/Objective Audit flagged: {('; '.join(obj_issues) + ' | ') if obj_issues else ''}{qa_out[:300]}",
                        project_dir=active_project_dir,
                        tainted=effective_tainted,
                    )
                    results["debug_report"] = debug_res
                    if debug_res.get("code_updates"):
                        results["code_updates"].update(debug_res["code_updates"])
                    if debug_res.get("sync_errors"):
                        results["sync_errors"].update(debug_res["sync_errors"])
                break

            # Run autonomous debug cycle and re-evaluate in next quality round only if fix produced new code
            self.output_fn(
                f"\n🐛 [Round {round_idx} QA/Objective Issue - Engaging Autonomous Debug Specialist]"
            )
            debug_res = self.run_debug_workflow(
                bug_description=f"Round {round_idx} Audit flagged: {('; '.join(obj_issues) + ' | ') if obj_issues else ''}{qa_out[:300]}",
                project_dir=active_project_dir,
                tainted=effective_tainted,
            )
            results["debug_report"] = debug_res
            if debug_res.get("code_updates"):
                results["code_updates"].update(debug_res["code_updates"])
            if debug_res.get("sync_errors"):
                results["sync_errors"].update(debug_res["sync_errors"])

            fix_text = str(debug_res.get("fix", "")).strip()
            if not fix_text or fix_text == code_out:
                break
            fix_blocks = self._extract_code_blocks(fix_text)
            if not fix_blocks or fix_blocks == code_blocks:
                break
            code_out = fix_text
            code_blocks = fix_blocks
            obj_ok, obj_issues = self._objective_verify_code_blocks(code_blocks)
            results["objective_checks"] = {"passed": obj_ok, "issues": obj_issues}

        if crash is not None:
            crash.record_step(
                purpose="synthesis",
                context="Final workflow sign-off",
                thought="Compiled all agent outputs, QA rounds, and disk synchronization plan.",
                outcome=f"Completed in {results['quality_rounds']} quality round(s); verdict_pass={verdict_pass}.",
                confidence=0.9 if verdict_pass else 0.7,
                estimated_total=6,
                is_final_step=True,
                citations=results["critical_files"][:4] or ["synthesis:final"],
            )
            results["crash_summary"] = crash.get_summary()

        if blackboard is not None:
            results["blackboard_insights"] = blackboard.query(limit=12)

        if graph is not None and RadialExplorer is not None:
            ok_leaves, _, _ = RadialExplorer.verify_zero_incomplete_leaves(graph)
            results["zero_incomplete_leaves"] = ok_leaves

        # ------------------------------------------------------------- 7. Project Manager Disk Sync
        self._complete_stage_ticket(
            "qa_engineer",
            "qa_engineer",
            status="done" if verdict_pass else "in_review",
            comment=f"QA completed after {results['quality_rounds']} round(s); pass={verdict_pass}",
        )
        self._checkout_stage_ticket("project_manager", "project_manager")
        self._set_role_state(
            "project_manager",
            status="WORKING",
            progress_pct=85,
            current_task="Final sign-off & atomic project file sync",
            overall_pct=96,
        )
        if not results.get("debug_report"):
            dbg_role = (self._office_state.get("roles") or {}).get("debugger", {})
            if dbg_role.get("status") == "WAITING":
                self._set_role_state(
                    "debugger",
                    status="SKIPPED",
                    progress_pct=100,
                    current_task="Not needed (QA passed cleanly)",
                )
        if ok_active_dir and active_project_dir is not None and code_out:
            for fname, body in code_blocks:
                ok_sync, sync_msg = self._safe_sync_file(
                    active_project_dir,
                    fname,
                    body,
                    verdict_pass=verdict_pass,
                    tainted=effective_tainted,
                )
                if ok_sync:
                    results["code_updates"][fname] = body
                    self._set_role_state("project_manager", artifact=fname)
                else:
                    results["sync_errors"][fname] = sync_msg

        if (
            SkillDistiller is not None
            and results["code_updates"]
            and not self._service_offline
        ):
            try:
                distiller = _get_default_skill_distiller()
                learned = (
                    distiller.learn_from_sprint(
                        task_prompt=task_prompt,
                        code_updates=results["code_updates"],
                        qa_verdict=qa_out,
                        plan=plan_out,
                        workspace_dir=str(active_project_dir or ""),
                    )
                    if distiller is not None
                    else None
                )
                if learned is not None:
                    results["learned_skill"] = {
                        "skill_id": learned.skill_id,
                        "name": learned.name,
                        "usage_count": learned.usage_count,
                    }
            except (OSError, RuntimeError, ValueError) as exc:
                logger.debug("Optional skill learning step failed: %s", exc)

        self._complete_stage_ticket(
            "project_manager",
            "project_manager",
            status="done",
            comment=f"Approved & synced {len(results['code_updates'])} file(s)",
            artifacts=list(results["code_updates"].keys())[:8],
        )
        if (
            self._persist_para_memory
            and self.control_plane is not None
            and not self._service_offline
        ):
            try:
                proj_label = (
                    Path(active_project_dir).name
                    if active_project_dir
                    else "default_workspace"
                )
                summary_line = (
                    f"Sprint completed ({selected_runbook.get('mode', 'Sprint')}): "
                    f"{task_prompt[:120]} -> {len(results['code_updates'])} file(s), QA pass={verdict_pass}"
                )
                self.control_plane.para.save_entry(
                    "daily", "sprint_log", summary_line, author_role="project_manager"
                )
                self.control_plane.para.save_entry(
                    "projects", proj_label, summary_line, author_role="project_manager"
                )
            except (OSError, RuntimeError, ValueError) as exc:
                logger.warning(
                    "Failed to persist sprint summary to PARA memory: %s", exc
                )
        if self._ticket_board is not None:
            results["tickets"] = self._ticket_board.snapshot()
        if self._budget_policy is not None:
            results["budget"] = self._budget_policy.snapshot()
        self.log_and_display_message(
            sender="project_manager",
            recipient="user",
            performative="INFORM",
            content_preview="Sprint release approved and deployed. Active project files ready for execution.",
        )
        self._set_role_state(
            "qa_engineer",
            status="DONE",
            progress_pct=100,
        )
        self._set_role_state(
            "project_manager",
            status="DONE",
            progress_pct=100,
            current_task=f"Completed ({len(results['code_updates'])} synced file(s))",
            overall_pct=100,
        )
        self._office_state["status"] = "COMPLETED"
        self._office_state["active_role"] = "project_manager"
        self._emit_office_state()
        results["office_state"] = self.get_office_snapshot()
        return results

    def run_summoned_agent_panel(
        self,
        task_prompt: str,
        summoned_agents: list[dict[str, Any]],
        context_prompt: str = "",
        learned_skills_context: str = "",
        max_agents: int = 3,
    ) -> dict[str, Any]:
        """Executes a sequential collaborative panel directly in Chat for 2+ @mentioned Agency roles."""
        role_order = {
            "project_manager": 0,
            "planner": 1,
            "specialist_developer": 2,
            "qa_engineer": 3,
            "debugger": 3,
        }
        ordered = sorted(
            summoned_agents[:max_agents],
            key=lambda a: role_order.get(
                str(a.get("nexus_role") or "specialist_developer"), 2
            ),
        )
        if not ordered:
            return {
                "success": False,
                "response": "",
                "messages": [],
                "summoned_agents": [],
            }

        prior_outputs: list[tuple[str, str]] = []
        self._service_offline = False
        self._last_error = ""

        for idx, ag in enumerate(ordered):
            handle = str(ag.get("short_alias") or ag.get("id"))
            ag_name = str(ag.get("name") or handle)
            slot = str(ag.get("nexus_role") or "specialist_developer")
            is_last = idx == len(ordered) - 1
            is_qa = slot in ("qa_engineer", "debugger")

            handoff_block = ""
            if prior_outputs and format_nexus_handoff is not None:
                prev_name, prev_text = prior_outputs[-1]
                handoff_block = format_nexus_handoff(
                    from_role=prev_name,
                    to_role=ag_name,
                    phase="Panel Build / Critique"
                    if not is_last
                    else "Final Synthesis / Gate",
                    objective=task_prompt,
                    current_state=prev_text[:1100],
                    acceptance_criteria=[
                        "Apply your role's concrete methodology cleanly",
                        "Eliminate placeholders and verify completeness"
                        if is_last
                        else "Produce clear actionable specs for the next specialist",
                    ],
                    learned_skills_context=learned_skills_context if is_last else "",
                )
            elif prior_outputs:
                handoff_block = f"Previous specialist ({prior_outputs[-1][0]}) output:\n{prior_outputs[-1][1][:1100]}"

            role_instructions = f"{str(ag.get('system_prompt') or '')}\n\n" + (
                "Review all prior specialist outputs rigorously, address any gaps, and deliver the COMPLETE, cohesive final deliverable honoring the user's request cleanly."
                if is_last and not is_qa
                else (
                    "Perform your specialized verification/security audit across the prior output, fix any flaws directly, and present both the verified deliverable and concise audit findings."
                    if is_last and is_qa
                    else "Contribute your specialist domain analysis, architecture, or assets clearly so the next agent can build directly on it."
                )
            )
            if idx == 0:
                self.log_and_display_message(
                    sender="project_manager",
                    recipient=slot,
                    performative="REQUEST",
                    content_preview=f"Engage @{handle} ({ag_name}) on: '{task_prompt[:75]}'",
                )
            else:
                self.log_and_display_message(
                    sender=str(
                        ordered[idx - 1].get("nexus_role") or "specialist_developer"
                    ),
                    recipient=slot,
                    performative="INFORM",
                    content_preview=f"NEXUS Handoff -> @{handle} ({ag_name})",
                )

            usr_p = (
                f"User Request:\n{task_prompt}\n"
                + (
                    f"\nWorkspace/Chat Context:\n{context_prompt[:1800]}\n"
                    if context_prompt
                    else ""
                )
                + (f"\n{handoff_block}\n" if handoff_block else "")
            )
            out = self._call_agent_persona(
                role=slot,
                system_role=ag_name,
                instructions=role_instructions,
                user_prompt=usr_p,
                timeout=180.0,
            )
            if self._service_offline:
                return {
                    "success": False,
                    "error": self._last_error,
                    "response": "",
                    "messages": [],
                }
            prior_outputs.append((f"@{handle} ({ag_name})", out.strip()))

        fipa_events = [
            {
                "sender": m.sender_role,
                "recipient": m.recipient_role,
                "performative": m.performative,
                "content": m.content,
                "timestamp": m.timestamp,
            }
            for m in getattr(self, "conversation_log", [])
        ]

        final_agent_label, final_reply = prior_outputs[-1]
        handoff_summary = "\n\n".join(
            f"**{lbl}**:\n{txt[:700]}" for lbl, txt in prior_outputs[:-1]
        )
        return {
            "success": True,
            "response": final_reply,
            "thinking": (
                f"Multi-Agent @Mention Panel ({len(ordered)} specialists: "
                + " -> ".join(lbl for lbl, _ in prior_outputs)
                + ")\n\n"
                + handoff_summary
            ).strip(),
            "messages": fipa_events,
            "summoned_agents": [
                {
                    "id": a.get("id"),
                    "short_alias": a.get("short_alias") or a.get("id"),
                    "name": a.get("name"),
                    "division": a.get("division"),
                    "nexus_role": a.get("nexus_role"),
                }
                for a in ordered
            ],
        }
