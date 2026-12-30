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

import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any

from research import (
    ast_guard as ast_guard,
)
from research import (
    ingest as ingest,
)
from research import (
    net_guard as net_guard,
)
from research.atomic_io import atomic_write_text as _shared_atomic_write_text
from research.capabilities import (
    Grant as Grant,
)
from research.capabilities import (
    PermissionDenied as PermissionDenied,
)
from research.capabilities import (
    Risk as Risk,
)
from research.capabilities import (
    Tool as Tool,
)
from research.capabilities import (
    ToolBroker as ToolBroker,
)
from research.capabilities import (
    ToolRequest as ToolRequest,
)

logger = logging.getLogger("pai.multi_agent")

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
        from research.internet_service import is_internet_enabled

        return bool(is_internet_enabled())
    except Exception:
        return False


def _is_cloud_model_name(model_name: str) -> bool:
    try:
        from research.cloud_ai import is_cloud_model

        return bool(is_cloud_model(model_name or ""))
    except Exception:
        return False


def _has_usable_cloud_models() -> bool:
    """Return True if keyed, custom-configured, or zero-key cloud models are usable."""
    try:
        from research.cloud_ai import (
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
        from research.memory_optimizer import get_host_ram_stats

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
        from research.local_sidecars import (
            SidecarRuntimeManager,
            find_llama_server_binary,
        )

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
        from research.service_manager import fetch_ollama_tags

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
            from research.cloud_ai import is_cloud_model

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
                from research.cloud_ai import is_cloud_model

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
