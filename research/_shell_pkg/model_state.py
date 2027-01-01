"""Model discovery and active-model switching helpers for ``research.shell``."""

from __future__ import annotations

import logging
import os
import sys

from research._pai_pkg.runtime import probe_ollama_server
from research._shell_pkg import terminal as _term
from research._shell_pkg.terminal import (
    BOLD,
    CYAN,
    DIM,
    GREEN,
    colorize,
    get_install_root_version,
    get_resident_model_name,
    set_terminal_title,
)

_diagnostic_log = logging.getLogger(__name__)


def get_available_models() -> list[str]:
    """Returns list of installed local model names from Ollama, or fallback catalog."""
    try:
        info = probe_ollama_server()
        if info.get("reachable") and info.get("models"):
            return list(info["models"])
    except Exception:
        _diagnostic_log.debug("Optional operation unavailable in get_available_models")
    try:
        from research.router import ModelRouter

        router = ModelRouter(load_system_profile=True)
        return list(router.candidates.keys())
    except Exception:
        _diagnostic_log.debug("Optional operation unavailable in get_available_models")
    return ["qwen2.5-coder:7b", "qwen2.5-coder:1.5b", "llama3.2:3b", "llama3.2:1b"]


def resolve_model_name(query: str) -> str | None:
    """Resolves exact or fuzzy model name to an available model."""
    q = query.strip().lower()
    avail = get_available_models()
    for m in avail:
        if m.lower() == q:
            return m
    for m in avail:
        base = m.split(":")[0].lower()
        if base == q:
            return m
    matches = [m for m in avail if q in m.lower()]
    if len(matches) == 1:
        return matches[0]
    elif len(matches) > 1:
        for m in matches:
            if m.lower().startswith(q):
                return m
        return matches[0]
    return None


def switch_active_model(target_model_str: str, stream=sys.stdout) -> tuple[bool, str]:
    """
    Switches active resident model override in the shell.
    Supports both local models and 3rd-party Cloud AI models (Gemini, OpenAI, etc.).
    Updates terminal title bar and status prompt.
    """
    # Check for 3rd-Party Cloud AI models
    try:
        from research.cloud_ai import is_cloud_model, set_active_cloud_model

        if is_cloud_model(target_model_str):
            set_active_cloud_model(target_model_str)
            _term._active_model_override = target_model_str
            os.environ["PAI_ACTIVE_MODEL"] = target_model_str
            ver = get_install_root_version()
            set_terminal_title(
                f"HUGUR {ver} | Model: {target_model_str} [Cloud] | Developed by Hirusha Suhan",
                stream,
            )
            return True, f"Active model switched to cloud model '{target_model_str}'"
    except Exception:
        _diagnostic_log.debug("Optional operation unavailable in switch_active_model")

    resolved = resolve_model_name(target_model_str)
    avail = get_available_models()
    if not resolved:
        avail_list = "\n  - " + "\n  - ".join(avail)
        return (
            False,
            f"Error: Model '{target_model_str}' not found.\nAvailable installed models:{avail_list}",
        )

    _term._active_model_override = resolved
    os.environ["PAI_ACTIVE_MODEL"] = resolved

    ver = get_install_root_version()
    set_terminal_title(
        f"HUGUR {ver} | Model: {resolved} | Developed by Hirusha Suhan", stream
    )
    return True, f"Active model switched to '{resolved}'"


def format_models_list(color_enabled: bool = False) -> str:
    """Formats available models with active indicator and memory info."""
    avail = get_available_models()
    current = get_resident_model_name()
    lines = [colorize("=== Available Local Models ===", BOLD, color_enabled)]
    for m in avail:
        if m == current:
            prefix = colorize(" ● [ACTIVE] ", GREEN, color_enabled)
        else:
            prefix = "   [      ] "
        lines.append(f"{prefix}{colorize(m, CYAN, color_enabled)}")

    try:
        from research.cloud_ai import list_available_cloud_models

        cloud_models = list_available_cloud_models()
        if cloud_models:
            lines.append("")
            lines.append(
                colorize("=== 3rd-Party Cloud AI Models ===", BOLD, color_enabled)
            )
            for cm in cloud_models:
                m_name = cm["model"]
                prov = cm["display_provider"]
                badge = " [Key Ready]" if cm["has_key"] else " [No Key - /api set]"
                if m_name == current:
                    prefix = colorize(" ● [ACTIVE] ", GREEN, color_enabled)
                else:
                    prefix = "   [      ] "
                lines.append(
                    f"{prefix}{colorize(m_name, CYAN, color_enabled)} ({prov}{badge})"
                )
    except Exception:
        _diagnostic_log.debug("Optional operation unavailable in format_models_list")

    lines.append(colorize("─" * 40, DIM, color_enabled))
    lines.append(
        colorize(
            f"To switch model, type: /model <name> (e.g. /model {avail[0] if avail else 'gemini'})",
            DIM,
            color_enabled,
        )
    )
    return "\n".join(lines)
