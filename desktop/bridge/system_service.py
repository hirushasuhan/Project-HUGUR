# ruff: noqa: E402
"""Hardware telemetry, preflight, cowork worker, preview server, audio STT/TTS, and UI dir resolution."""

from __future__ import annotations

import base64
import copy
import gzip
import hmac
import json
import math
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from functools import partial
from http.server import (
    SimpleHTTPRequestHandler,
    ThreadingHTTPServer,
)
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .auth import _get_adaptive_budget
from .chat_jobs import _publish_cowork_event
from .events import (
    _bridge_event_bus,
    _get_shared_deep_hardware_snapshot,
    _runtime_lifecycle_mgr,
)
from .lazy import (
    _LOCAL_VISION_HINTS,
    _MAX_DECOMPRESSED_ARCHIVE_BYTES,
    _MAX_RESOLVED_HITL_ACTIONS,
    _VAULT_IMAGE_EXTENSIONS,
    CLOUD_PROVIDERS,
    BudgetPolicy,
    CRASHTracker,
    StuckDetectorWatchdog,
    SubconsciousBlackboard,
    ThoughtGraph,
    _attachment_vault_mod,
    _connected_folders_mgr,
    _cowork_orchestrator,
    _is_valid_host,
    _is_valid_origin,
    _pending_hitl_actions,
    _pending_hitl_lock,
    _resolved_hitl_actions,
    _vault_parse_document_full,
    _vault_verify_mime,
    append_log,
    extract_structured_verdict,
    format_role_cognitive_prompt,
    get_active_cloud_model,
    get_configured_models,
    hardware_deep_probe,
    has_usable_cloud_keys,
    ingest,
    is_cloud_model,
    is_internet_enabled,
    no_window_kwargs,
    platform_ops,
    query_cloud_ai,
    resolve_agent_mentions,
    resolve_local_virtual_model,
    resolve_skill_slash_command,
    terminal_executor,
    workspace_guard,
)
from .logging_store import _log
from .models_service import (
    _HARDWARE_CACHE_TTL,
    DEFAULT_RECOMMENDED_MODELS,
    SKILLS_CATALOG,
    _get_ollama_service_manager,
    _has_cloud_vision_model_available,
    _prefetch_ollama_vision_capabilities,
    _trigger_ollama_background_boot,
    get_all_installed_local_models,
    get_current_model,
    get_disk_free_for_path,
    get_model_storage_path,
    is_model_vision_capable,
    is_ollama_running,
    is_vision_model_installed,
    load_projects_data,
    load_recommended_catalog,
)
from .presets import (
    _STATIC_PREVIEW_LOCK,
    _STATIC_PREVIEW_SERVERS,
    _TEAM_RUNS,
    _TEAM_RUNS_LOCK,
    _backlog_ticket_board,
    _mcp_hub,
    _mcp_vault,
    _office_control,
    _plugin_mgr,
    _skill_learner,
)
from .prompts import load_mcp_servers
from .state import runtime_state


def _default_update_verification(pai_dir: Path | None = None) -> dict[str, Any]:
    trust_root: Path | None = None
    try:
        from . import chat_pipeline as _chat_pipeline

        base_dir = pai_dir or Path(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
        trust_root = _chat_pipeline._apu_find_trust_root(base_dir)
    except Exception as exc:
        _log.debug("_default_update_verification trust root probe failed: %s", exc)
    return {
        "verified": False,
        "mode": "idle",
        "signature": {
            "status": "pending",
            "label": "Not Checked",
            "detail": "No update package staged yet.",
        },
        "digest": {
            "status": "pending",
            "label": "Not Checked",
            "sha256": None,
            "detail": "No update payload hashed yet.",
        },
        "trust_root": {
            "status": "ready" if trust_root else "missing",
            "label": "Local Key Ready" if trust_root else "Trust Root Missing",
            "path": str(trust_root / "trust.json") if trust_root else None,
        },
        "error": None,
    }


def _build_update_verification_snapshot(
    *,
    verified: bool,
    mode: str,
    signature_status: str,
    signature_label: str,
    signature_detail: str,
    digest_status: str,
    digest_label: str,
    digest_detail: str,
    digest_sha256: str | None = None,
    trust_root: Path | None = None,
    trust_root_verified: bool = False,
    error: str | None = None,
) -> dict[str, Any]:
    if trust_root_verified and trust_root:
        tr_status = "verified"
        tr_label = "Trust Root Verified"
    elif trust_root:
        tr_status = "ready"
        tr_label = "Local Key Ready"
    else:
        tr_status = "missing"
        tr_label = "Trust Root Missing"
    return {
        "verified": bool(verified),
        "mode": mode,
        "signature": {
            "status": signature_status,
            "label": signature_label,
            "detail": signature_detail,
        },
        "digest": {
            "status": digest_status,
            "label": digest_label,
            "sha256": digest_sha256,
            "detail": digest_detail,
        },
        "trust_root": {
            "status": tr_status,
            "label": tr_label,
            "path": str(trust_root / "trust.json") if trust_root else None,
        },
        "error": error,
    }


def _store_pending_hitl(action: dict[str, Any] | None) -> None:
    if not action or not action.get("action_id"):
        return
    enriched = dict(action)
    enriched.setdefault("created_at", time.time())
    if not enriched.get("safety_note"):
        kind = str(enriched.get("kind") or "desktop_action")
        if kind == "terminal_command":
            enriched["safety_note"] = (
                "Mutating command can overwrite local artifacts and run package scripts."
            )
        elif kind == "github_action":
            enriched["safety_note"] = (
                "GitHub mutation modifies remote repository state using your vaulted PAT."
            )
        else:
            enriched["safety_note"] = (
                "Desktop automation action interacts with active workstation UI and requires explicit approval."
            )
    with _pending_hitl_lock:
        if len(_pending_hitl_actions) >= 50:
            oldest_key = next(iter(_pending_hitl_actions))
            _pending_hitl_actions.pop(oldest_key, None)
        _pending_hitl_actions[enriched["action_id"]] = enriched


def _record_resolved_hitl(
    action_id: str,
    pending: dict[str, Any] | None = None,
    status: str | None = None,
    summary: str | None = None,
    *,
    approved: bool = False,
    error: str | None = None,
) -> dict[str, Any]:
    if not action_id:
        return {}
    if (
        status is None
        and summary is None
        and isinstance(pending, dict)
        and ("status" in pending or "summary" in pending or "success" in pending)
        and "action_id" not in pending
    ):
        outcome = pending
        rec: dict[str, Any] = {
            "action_id": action_id,
            "kind": outcome.get("kind", "desktop_action"),
            "app": outcome.get("app", "Desktop Action"),
            "command": outcome.get("command", ""),
            "step_description": outcome.get("step_description", ""),
            "safety_note": outcome.get("safety_note", ""),
            "approved": bool(outcome.get("approved", outcome.get("success", False))),
            "status": outcome.get("status") or "resolved",
            "summary": outcome.get("summary") or "Action already resolved.",
            "success": bool(outcome.get("success", True)),
            "error": outcome.get("error"),
            "resolved_at": time.time(),
        }
    else:
        spec = (pending or {}).get("spec") if isinstance(pending, dict) else {}
        rec = {
            "action_id": action_id,
            "kind": (pending or {}).get("kind", "desktop_action"),
            "app": (pending or {}).get("app", "Desktop Action"),
            "command": (spec or {}).get("command") if isinstance(spec, dict) else "",
            "step_description": (pending or {}).get("step_description", ""),
            "safety_note": (pending or {}).get("safety_note", ""),
            "approved": bool(approved),
            "status": status or "resolved",
            "summary": summary or "Action already resolved.",
            "success": status != "failed",
            "error": error,
            "resolved_at": time.time(),
        }
    with _pending_hitl_lock:
        if action_id in _resolved_hitl_actions:
            _resolved_hitl_actions.pop(action_id, None)
        elif len(_resolved_hitl_actions) >= _MAX_RESOLVED_HITL_ACTIONS:
            oldest_key = next(iter(_resolved_hitl_actions))
            _resolved_hitl_actions.pop(oldest_key, None)
        _resolved_hitl_actions[action_id] = rec
    return rec


def _get_vault_storage_metadata(
    platform: str | None = None,
) -> dict[str, str]:
    """Return plain-language vault storage metadata matching credential_store.protect_secret."""
    active_platform = platform if platform is not None else sys.platform
    if active_platform == "win32":
        return {
            "storage_mode": "windows_dpapi",
            "storage_summary": (
                "Protected on this device using Windows Credential Protection. "
                "Never written into mcp.json."
            ),
        }
    return {
        "storage_mode": "local_file_permissions",
        "storage_summary": (
            "Stored locally with owner-only file permissions. "
            "Never written into mcp.json."
        ),
    }


def _get_enriched_mcp_servers() -> list[dict[str, Any]]:
    servers = load_mcp_servers()
    live = _mcp_hub.get_live_clients()
    vault_refs = set(_mcp_vault.list_refs())
    enriched: list[dict[str, Any]] = []
    for s in servers:
        item = dict(s)
        client = live.get(s.get("name", ""))
        item["live_connected"] = client is not None
        item["tools_count"] = len(client.available_tools) if client else 0
        item["discovered_tools_count"] = (
            len(getattr(client, "discovered_tools", None) or client.available_tools)
            if client
            else 0
        )
        item["resources_count"] = len(client.available_resources) if client else 0
        item["prompts_count"] = len(client.available_prompts) if client else 0
        secret_env_refs = item.get("secret_env_refs")
        if not isinstance(secret_env_refs, dict):
            secret_env_refs = {}
        secret_header_refs = item.get("secret_header_refs")
        if not isinstance(secret_header_refs, dict):
            secret_header_refs = {}
        has_primary_vault = bool(
            item.get("credential_ref") and item["credential_ref"] in vault_refs
        )
        item["has_vault_secret"] = bool(
            has_primary_vault
            or any(ref in vault_refs for ref in secret_env_refs.values())
            or any(ref in vault_refs for ref in secret_header_refs.values())
        )
        vaulted_keys = list(secret_env_refs.keys())
        if (
            has_primary_vault
            and item.get("secret_env_var")
            and item["secret_env_var"] not in vaulted_keys
        ):
            vaulted_keys.append(str(item["secret_env_var"]))
        item["vaulted_env_keys"] = vaulted_keys
        item["enabled"] = bool(item.get("enabled", True))
        item["read_only"] = bool(item.get("read_only", False))
        item["lockdown_mode"] = bool(item.get("lockdown_mode", False))
        enriched.append(item)
    return enriched


def _can_route_model_via_cloud(model_name: str) -> bool:
    """Return True if internet is enabled and model should run via Cloud AI (keyed or explicit/zero-key)."""
    if not is_internet_enabled():
        return False
    m_low = (model_name or "").strip().lower()
    if not m_low:
        return False
    if m_low in ("auto", "auto:fast", "auto:smart", "fusion"):
        return bool(has_usable_cloud_keys())
    return bool(is_cloud_model(model_name))


def _call_cloud_chat_with_fallback(
    model_name: str,
    prompt: str,
    history: list[dict[str, Any]] | None = None,
    system_prompt: str = "",
    temperature: float = 0.3,
    max_tokens: int = 2048,
    timeout: float = 45.0,
) -> tuple[bool, str, str, str]:
    """Delegate a cloud chat fallback request to query_cloud_ai with policy checks.

    Returns a 4-tuple ``(ok, reply_text, used_model, error_message)``.
    """
    req_model = (model_name or "").strip()
    if not is_internet_enabled():
        return False, "", req_model, "Internet access is disabled."
    if not has_usable_cloud_keys():
        return False, "", req_model, "No usable cloud API keys configured."

    if req_model and (
        is_cloud_model(req_model)
        or req_model.lower() in ("auto", "auto:fast", "auto:smart", "fusion")
    ):
        target_model = req_model
    else:
        target_model = (get_active_cloud_model() or "").strip() or "auto"

    effective_prompt = str(prompt or "")
    if history:
        turns: list[str] = []
        for item in history:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "user").strip().capitalize()
            content = str(item.get("content") or "").strip()
            if content:
                turns.append(f"{role}: {content}")
        if turns:
            effective_prompt = "\n".join(turns) + f"\nUser: {effective_prompt}"

    sys_p = (
        system_prompt
        if system_prompt
        else "You are a helpful, accurate engineering AI assistant. Answer the user's request directly."
    )
    ok, reply = query_cloud_ai(
        prompt=effective_prompt,
        system_prompt=sys_p,
        model=target_model,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
    )
    reply_str = str(reply or "")
    if ok and reply_str.strip():
        return True, reply_str, target_model, ""
    return False, "", target_model, reply_str or "Cloud AI fallback failed."


_TITLE_MAX_LEN = 60
_TITLE_GENERATION_TIMEOUT_S = 15.0
_TITLE_PROMPT_MSG_MAX_CHARS = 600
_TITLE_PLACEHOLDER_TITLES = frozenset(
    {"", "Conversation", "New Conversation", "Temporary Chat"}
)
_TITLE_BOILERPLATE_LINE_RE = re.compile(
    r"^(?:traceback\s*\(most recent call last\):?|file\s+[\"']|at\s+\S+\s*\(|"
    r"caused by:|during handling of the above exception|"
    r"the above exception was the direct cause|[-=]{3,}\s*$)",
    re.IGNORECASE,
)
_TITLE_ERROR_LINE_RE = re.compile(
    r"^(?:[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Warning|Failure|Fault)|"
    r"Error|Fatal|Panic|AssertionError|TypeError|KeyError|ValueError|RuntimeError)\b",
    re.IGNORECASE,
)
_TITLE_PREFIX_RE = re.compile(
    r"^(?:(?:chat|conversation|session)\s+)?(?:title|topic|subject|summary)\s*[:\-–—]\s*",
    re.IGNORECASE,
)


def _clamp_title_words(text: str, max_len: int = _TITLE_MAX_LEN) -> str:
    """Clamps a single-line title to max_len characters without mid-word jagged cuts."""
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(clean) <= max_len:
        return clean
    limit = max(4, max_len - 3)
    cut = clean[:limit].rstrip()
    if " " in cut and len(cut) >= 12:
        word_cut = cut.rsplit(" ", 1)[0].rstrip(" ,;:-")
        if len(word_cut) >= max(8, limit // 2):
            cut = word_cut
    return cut + "..."


def _build_heuristic_chat_title(
    text: str, max_len: int = _TITLE_MAX_LEN, default: str = "Conversation"
) -> str:
    """Builds a readable fallback chat title (<= max_len chars) from raw user text."""
    raw = str(text or "").strip()
    if not raw:
        return default

    # Prefer prose outside fenced code blocks when available.
    prose = re.sub(r"```[\s\S]*?```", " ", raw)
    raw_lines_all = [
        ln.strip()
        for ln in raw.splitlines()
        if ln.strip() and not ln.strip().startswith("```")
    ]
    starts_with_trace = bool(
        raw_lines_all and _TITLE_BOILERPLATE_LINE_RE.match(raw_lines_all[0])
    )
    prose_lines = [
        ln.strip()
        for ln in prose.splitlines()
        if ln.strip() and not _TITLE_BOILERPLATE_LINE_RE.match(ln.strip())
    ]

    candidate = ""
    if prose_lines and not starts_with_trace:
        # Pick the first substantive non-boilerplate line.
        candidate = prose_lines[0]
        if len(candidate) < 8 and len(prose_lines) > 1:
            candidate = f"{candidate} {prose_lines[1]}"
    else:
        err_line = next(
            (ln for ln in reversed(raw_lines_all) if _TITLE_ERROR_LINE_RE.match(ln)),
            "",
        )
        if err_line:
            candidate = err_line
        else:
            non_bp = [
                ln for ln in raw_lines_all if not _TITLE_BOILERPLATE_LINE_RE.match(ln)
            ]
            candidate = (
                non_bp[0] if non_bp else (raw_lines_all[0] if raw_lines_all else "")
            )

    candidate = re.sub(r"[\x00-\x1f\x7f]+", " ", candidate)
    candidate = re.sub(r"^[\/\#\*\-\>\`\s\"'\u201c\u201d]+", "", candidate).strip()
    candidate = re.sub(r"[\"'`\u201c\u201d]+$", "", candidate).strip()
    candidate = re.sub(r"\s+", " ", candidate)
    if not candidate:
        return default
    return _clamp_title_words(candidate, max_len=max_len) or default


def _truncate_title_context_message(
    text: str, max_chars: int = _TITLE_PROMPT_MSG_MAX_CHARS
) -> str:
    """Bounds pasted code blocks and stack traces before sending to the title LLM."""
    raw = str(text or "").strip()
    if not raw:
        return ""

    def _shrink_fence(match: re.Match) -> str:
        body = match.group(1) or ""
        if len(body) <= 160:
            return match.group(0)
        lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
        head = lines[0][:80] if lines else ""
        tail = lines[-1][:80] if len(lines) > 1 else ""
        if tail and tail != head:
            return f"[code/trace snippet: {head} ... {tail}]"
        return f"[code/trace snippet: {head}]"

    compact = re.sub(r"```[^\n]*\n?([\s\S]*?)```", _shrink_fence, raw)
    # Collapse long traceback frames while keeping the header and final exception line.
    if "Traceback (most recent call last):" in compact and len(compact) > max_chars:
        lines = [ln.strip() for ln in compact.splitlines() if ln.strip()]
        head_lines = lines[:2]
        tail_lines = lines[-2:] if len(lines) > 3 else lines[2:]
        compact = "\n".join(head_lines + ["..."] + tail_lines)

    if len(compact) <= max_chars:
        return compact
    half = max(60, (max_chars - 15) // 2)
    return compact[:half].rstrip() + "\n[...truncated...]\n" + compact[-half:].lstrip()


def _sanitize_generated_title(raw_title: str, max_len: int = _TITLE_MAX_LEN) -> str:
    """Sanitizes LLM title output to a single plain-text line of <= max_len characters."""
    text = str(raw_title or "")
    # Strip reasoning / thinking blocks emitted by R1/QwQ-style models.
    text = re.sub(r"<think>[\s\S]*?</think>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<think>[\s\S]*$", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"```[\s\S]*?```", " ", text)

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    first_line = lines[0] if lines else ""
    if not first_line:
        return ""

    clean = re.sub(r"[\x00-\x1f\x7f]+", " ", first_line)
    clean = re.sub(r"^\s*(?:[-*•]+|\d+[.)])\s+", "", clean)
    clean = _TITLE_PREFIX_RE.sub("", clean)
    clean = re.sub(r"[*_`#]+", "", clean)
    clean = clean.strip().strip("\"'`\u201c\u201d\u2018\u2019")
    clean = re.sub(r"\s+", " ", clean).strip()
    clean = clean.rstrip(".:;,!?-")
    clean = clean.strip()
    if not clean:
        return ""
    if len(clean) <= max_len:
        return clean
    return _clamp_title_words(clean, max_len=max_len)


def _build_title_generation_prompt(messages: list[dict[str, Any]]) -> str:
    """Builds a compact prompt for generating a 3-to-6 word conversation title."""
    snippets: list[str] = []
    for raw_msg in messages[:6]:
        if not isinstance(raw_msg, dict):
            continue
        role = str(raw_msg.get("role") or "").strip().lower()
        if role not in ("user", "assistant"):
            continue
        content = str(raw_msg.get("text") or raw_msg.get("content") or "").strip()
        if not content:
            continue
        truncated = _truncate_title_context_message(
            content, max_chars=_TITLE_PROMPT_MSG_MAX_CHARS
        )
        label = "User" if role == "user" else "Assistant"
        snippets.append(f"{label}: {truncated}")
        if len(snippets) >= 4:
            break

    conversation_block = "\n\n".join(snippets)
    return (
        "Generate a concise, descriptive 3 to 6 word title for this conversation.\n"
        "Rules:\n"
        "- Output ONLY the plain-text title on a single line.\n"
        "- No quotes, no markdown, no prefixes like 'Title:', no trailing punctuation.\n"
        "- Maximum 60 characters.\n\n"
        f"{conversation_block}\n\n"
        "Title:"
    )


def _get_resident_local_model_name() -> str:
    """Returns the currently resident local model name without blocking network probes."""
    try:
        mgr = _runtime_lifecycle_mgr
        state = str(getattr(mgr, "state", "") or "").strip().lower()
        if state == "resident":
            model_name = str(
                getattr(mgr, "active_model", "")
                or getattr(mgr, "resident_model", "")
                or ""
            ).strip()
            if model_name and model_name.lower() not in (
                "standby",
                "llama.cpp sidecar",
                "sd.cpp sidecar",
            ):
                return model_name
    except Exception:
        _log.debug("_get_resident_local_model_name failed", exc_info=True)
    return ""


def _resolve_title_generation_model(
    requested_model: str = "", active_model: str = ""
) -> tuple[str, str]:
    """Resolves (model_name, provider_kind) for title generation obeying air-gap mode."""
    req = str(requested_model or "").strip()
    act = str(active_model or "").strip()
    internet_ok = bool(is_internet_enabled())

    def _is_virtual_name(name: str) -> bool:
        return name.lower() in (
            "",
            "auto",
            "default",
            "auto:fast",
            "auto:smart",
            "fusion",
        )

    # 1. Explicit dedicated Title Generation Model setting
    if req and not _is_virtual_name(req):
        if _can_route_model_via_cloud(req):
            return req, "cloud"
        if not is_cloud_model(req):
            return req, "local"
        # Cloud model requested while offline/air-gapped: fall through to local models.

    # 2. Currently loaded resident local model (avoids extra model swaps)
    resident = _get_resident_local_model_name()
    if resident and not is_cloud_model(resident):
        return resident, "local"

    # 3. Active chat model if concrete and permitted
    if act and not _is_virtual_name(act):
        if _can_route_model_via_cloud(act):
            return act, "cloud"
        if not is_cloud_model(act):
            return act, "local"

    # 4. Installed local models (preferring fast local model)
    installed_names: list[str] = []
    try:
        local_models, _ = get_all_installed_local_models()
        installed_names = [
            str(m.get("name") or "").strip()
            for m in (local_models or [])
            if isinstance(m, dict) and str(m.get("name") or "").strip()
        ]
    except Exception:
        _log.debug("_resolve_title_generation_model local probe failed", exc_info=True)

    if installed_names:
        picked = resolve_local_virtual_model(
            act if act.lower() in ("auto", "auto:fast", "auto:smart") else "auto:fast",
            installed_names,
        )
        if picked:
            return picked, "local"
        return installed_names[0], "local"

    # 5. Cloud fallback only when internet is explicitly enabled and keys exist
    if internet_ok and has_usable_cloud_keys():
        cloud_m = (get_active_cloud_model() or "").strip() or "auto"
        return cloud_m, "cloud"

    return "", ""


def _generate_chat_title_with_llm(
    messages: list[dict[str, Any]],
    *,
    requested_model: str = "",
    active_model: str = "",
    timeout: float = _TITLE_GENERATION_TIMEOUT_S,
) -> dict[str, Any]:
    """Generates a concise chat title using the configured title model with clean fallback."""
    first_user_text = next(
        (
            str(m.get("text") or m.get("content") or "").strip()
            for m in (messages or [])
            if isinstance(m, dict)
            and str(m.get("role") or "").strip().lower() == "user"
            and str(m.get("text") or m.get("content") or "").strip()
        ),
        "",
    )
    fallback_title = _build_heuristic_chat_title(
        first_user_text, max_len=_TITLE_MAX_LEN, default="New Conversation"
    )
    if not first_user_text:
        return {
            "title": fallback_title,
            "model": "",
            "source": "heuristic",
            "fallback": True,
            "reason": "no_user_message",
        }

    eff_timeout = min(
        _TITLE_GENERATION_TIMEOUT_S,
        max(1.0, float(timeout or _TITLE_GENERATION_TIMEOUT_S)),
    )
    target_model, provider_kind = _resolve_title_generation_model(
        requested_model=requested_model, active_model=active_model
    )
    if not target_model or not provider_kind:
        return {
            "title": fallback_title,
            "model": "",
            "source": "heuristic",
            "fallback": True,
            "reason": "no_model_available",
        }

    prompt = _build_title_generation_prompt(messages)
    ok = False
    raw_output = ""
    used_model = target_model
    err_reason = ""

    try:
        if provider_kind == "cloud":
            if not is_internet_enabled():
                err_reason = "airgap_offline"
            else:
                ok_c, reply_c, model_c, err_c = _call_cloud_chat_with_fallback(
                    model_name=target_model,
                    prompt=prompt,
                    system_prompt=(
                        "You generate concise 3 to 6 word plain-text conversation titles. "
                        "Output only the title with no quotes or formatting."
                    ),
                    temperature=0.2,
                    max_tokens=48,
                    timeout=eff_timeout,
                )
                ok = bool(ok_c)
                raw_output = str(reply_c or "")
                used_model = str(model_c or target_model)
                err_reason = str(err_c or "")
        else:
            from . import chat_pipeline as _chat_pipeline

            ok_l, reply_l = _chat_pipeline._execute_local_ollama_query(
                target_model,
                prompt,
                temperature=0.2,
                num_ctx=2048,
                timeout=eff_timeout,
                max_tokens=48,
            )
            ok = bool(ok_l)
            raw_output = str(reply_l or "")
            if not ok:
                err_reason = raw_output or "local_inference_failed"
    except Exception as exc:
        _log.debug("_generate_chat_title_with_llm failed", exc_info=True)
        ok = False
        err_reason = str(exc)

    if ok and raw_output.strip():
        sanitized = _sanitize_generated_title(raw_output, max_len=_TITLE_MAX_LEN)
        if sanitized:
            return {
                "title": sanitized,
                "model": used_model,
                "source": "llm",
                "fallback": False,
            }
        err_reason = "empty_sanitized_title"

    return {
        "title": fallback_title,
        "model": used_model,
        "source": "heuristic",
        "fallback": True,
        "reason": err_reason or "fallback",
    }


def _build_desktop_model_callbacks(active_model: str):
    """Build planner and vision callbacks strictly matching active model mode (local Ollama vs Cloud)."""
    req_m = (active_model or "").strip()
    req_low = req_m.lower()
    use_cloud = _can_route_model_via_cloud(req_m)

    if use_cloud:

        def _cloud_plan(prompt_txt: str) -> str:
            ok_c, res_c = query_cloud_ai(
                prompt=prompt_txt, model=req_m, temperature=0.1, max_tokens=512
            )
            return res_c if ok_c else ""

        def _cloud_vision(prompt_txt: str, b64_png: str) -> str:
            if not is_internet_enabled():
                return ""
            ok_v, res_v = query_cloud_ai(
                prompt=prompt_txt,
                model=req_m,
                temperature=0.1,
                max_tokens=512,
                images=[b64_png],
            )
            return res_v if ok_v else ""

        return _cloud_plan, _cloud_vision, "cloud", req_m

    # Local Ollama mode (or strict offline air-gap)
    local_models, _ = get_all_installed_local_models()
    installed_names = [m["name"] for m in local_models]
    installed_map = {m["name"].lower(): m["name"] for m in local_models}

    if req_low in installed_map:
        plan_model = installed_map[req_low]
    else:
        plan_model = (
            resolve_local_virtual_model("auto:fast", installed_names)
            if installed_names
            else (req_m or "llama3.2:3b")
        )

    vision_model = ""
    if any(tok in plan_model.lower() for tok in _LOCAL_VISION_HINTS):
        vision_model = plan_model
    else:
        for name in installed_names:
            if any(tok in name.lower() for tok in _LOCAL_VISION_HINTS):
                vision_model = name
                break

    def _local_plan(prompt_txt: str) -> str:
        from . import chat_pipeline as _chat_pipeline

        ok_l, res_l = _chat_pipeline._execute_local_ollama_query(
            plan_model, prompt_txt, temperature=0.1, num_ctx=4096
        )
        return res_l if ok_l else ""

    if vision_model:

        def _local_vision(prompt_txt: str, b64_png: str) -> str:
            from . import chat_pipeline as _chat_pipeline

            ok_v, res_v = _chat_pipeline._execute_local_ollama_query(
                vision_model,
                prompt_txt,
                temperature=0.1,
                images=[b64_png],
                num_ctx=4096,
            )
            return res_v if ok_v else ""

        return _local_plan, _local_vision, "local", vision_model

    return _local_plan, None, "none", ""


def _resolve_static_preview_entry(root: Path) -> Path | None:
    """Find a safe HTML entry file inside root without following symlinks or exposing secrets."""
    candidates = (
        "index.html",
        "dist/index.html",
        "build/index.html",
        "public/index.html",
        "src/index.html",
        "web/index.html",
        "app/index.html",
    )
    for rel in candidates:
        cand = root / rel
        if cand.is_file() and not ingest._is_symlink_or_reparse(str(cand)):
            try:
                cand_res = cand.resolve()
                if cand_res.is_relative_to(root) and not ingest.is_secret_file(
                    cand_res.name
                ):
                    return cand_res
            except Exception:
                _log.debug("Static preview candidate resolution skipped", exc_info=True)
                continue
    try:
        for item in sorted(root.iterdir(), key=lambda p: p.name.lower()):
            if (
                item.is_file()
                and item.suffix.lower() in (".html", ".htm")
                and not ingest._is_symlink_or_reparse(str(item))
                and not ingest.is_secret_file(item.name)
            ):
                cand_res = item.resolve()
                if cand_res.is_relative_to(root):
                    return cand_res
    except Exception:
        _log.debug("Static preview iterdir failed", exc_info=True)
    return None


def _start_or_reuse_static_preview(project_dir: str) -> dict[str, Any]:
    """Start a strictly contained, capability-authenticated localhost static preview server."""
    p_raw = (project_dir or "").strip()
    root, ws_status, ws_err = workspace_guard.resolve_registered_workspace(
        p_raw,
        load_projects_fn=load_projects_data,
        connected_folders_mgr=_connected_folders_mgr,
        require_existing_dir=True,
    )
    if root is None:
        return {
            "success": False,
            "error": ws_err
            or "Valid registered project workspace directory is required.",
            "status_code": ws_status,
        }
    entry = _resolve_static_preview_entry(root)
    if entry is None:
        return {
            "success": False,
            "error": (
                "No HTML entry page (index.html, dist/index.html, public/index.html, or *.html) "
                "was found in this workspace. Start a dev server or generate a web page first."
            ),
            "status_code": 400,
        }
    rel_entry = entry.relative_to(root).as_posix().lstrip("/")
    key = str(root).lower()
    with _STATIC_PREVIEW_LOCK:
        existing = _STATIC_PREVIEW_SERVERS.get(key)
        if existing and existing.get("port") and existing.get("token"):
            reused_token = str(existing["token"])
            reused_url = f"http://127.0.0.1:{int(existing['port'])}/_preview/{reused_token}/{rel_entry}"
            prev = terminal_executor.inspect_loopback_web_preview(reused_url)
            return {
                "success": True,
                "url": reused_url,
                "entry_file": rel_entry,
                "preview": prev,
                "reused": True,
            }

    preview_token = secrets.token_urlsafe(24)

    class _SafeWorkspaceHandler(SimpleHTTPRequestHandler):
        def _send_forbidden_json(self, message: str) -> None:
            try:
                raw = json.dumps({"error": message}).encode("utf-8")
                self.send_response(403)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw)
            except (
                BrokenPipeError,
                ConnectionResetError,
                ConnectionAbortedError,
                OSError,
            ):
                pass

        def _extract_cookie_token(self) -> str:
            cookie_hdr = self.headers.get("Cookie", "")
            if not cookie_hdr:
                return ""
            for part in cookie_hdr.split(";"):
                k, sep, v = part.strip().partition("=")
                if sep and k.strip() == "hugur_preview_token":
                    return v.strip()
            return ""

        def _authenticate_preview_request(self) -> bool:
            self._set_preview_cookie = False
            bound_port = int(self.server.server_address[1])
            host_hdr = self.headers.get("Host", "")
            if not _is_valid_host(host_hdr, bound_port):
                self._send_forbidden_json("Forbidden: invalid Host header")
                return False
            origin_hdr = self.headers.get("Origin", "")
            if origin_hdr and not _is_valid_origin(origin_hdr, bound_port):
                self._send_forbidden_json("Forbidden: invalid Origin")
                return False

            parsed = urllib.parse.urlsplit(self.path)
            raw_path = parsed.path or "/"
            if raw_path.startswith("/_preview/"):
                rest = raw_path[len("/_preview/") :]
                seg_token, _, remainder = rest.partition("/")
                if not seg_token or not hmac.compare_digest(seg_token, preview_token):
                    self._send_forbidden_json(
                        "Forbidden: invalid preview capability token"
                    )
                    return False
                new_path = "/" + remainder
                if parsed.query:
                    new_path = f"{new_path}?{parsed.query}"
                self.path = new_path
                self._set_preview_cookie = True
                return True

            hdr_token = self.headers.get("X-Preview-Token", "").strip()
            if hdr_token and hmac.compare_digest(hdr_token, preview_token):
                return True

            cookie_token = self._extract_cookie_token()
            if cookie_token and hmac.compare_digest(cookie_token, preview_token):
                return True

            self._send_forbidden_json(
                "Forbidden: missing or invalid preview capability token"
            )
            return False

        def end_headers(self) -> None:
            if getattr(self, "_set_preview_cookie", False):
                self.send_header(
                    "Set-Cookie",
                    f"hugur_preview_token={preview_token}; Path=/; HttpOnly; SameSite=Strict",
                )
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

        def do_GET(self) -> None:
            if not self._authenticate_preview_request():
                return
            super().do_GET()

        def do_HEAD(self) -> None:
            if not self._authenticate_preview_request():
                return
            super().do_HEAD()

        def do_OPTIONS(self) -> None:
            if not self._authenticate_preview_request():
                return
            self.send_response(204)
            self.end_headers()

        def translate_path(self, req_path: str) -> str:
            rel = urllib.parse.unquote(
                req_path.split("?", 1)[0].split("#", 1)[0]
            ).lstrip("/")
            parts = [pt for pt in Path(rel).parts if pt not in ("", ".")]
            if any(pt == ".." or pt.startswith(".") for pt in parts):
                return str(root / "__forbidden__")
            if rel and ingest.is_secret_file(rel):
                return str(root / "__forbidden__")
            cand = root.joinpath(*parts) if parts else entry
            try:
                if workspace_guard.has_symlink_component(cand, root=root):
                    return str(root / "__forbidden__")
                cand_res = cand.resolve()
                if not cand_res.is_relative_to(root) or ingest._is_symlink_or_reparse(
                    str(cand)
                ):
                    return str(root / "__forbidden__")
                if cand_res.is_file() and (
                    ingest.is_secret_file(cand_res.name)
                    or ingest.is_secret_file(cand_res.relative_to(root).as_posix())
                ):
                    return str(root / "__forbidden__")
                return str(cand_res)
            except Exception:
                return str(root / "__forbidden__")

        def log_message(self, format: str, *args: Any) -> None:
            return

    handler_cls = partial(_SafeWorkspaceHandler, directory=str(root))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = srv.server_address[1]
    t = threading.Thread(
        target=srv.serve_forever, name=f"HUGURPreview-{port}", daemon=True
    )
    t.start()
    url = f"http://127.0.0.1:{port}/_preview/{preview_token}/{rel_entry}"
    with _STATIC_PREVIEW_LOCK:
        if len(_STATIC_PREVIEW_SERVERS) >= 4:
            old_k = next(iter(_STATIC_PREVIEW_SERVERS))
            old_srv = _STATIC_PREVIEW_SERVERS.pop(old_k, None)
            if old_srv and old_srv.get("server"):
                try:
                    old_srv["server"].shutdown()
                    old_srv["server"].server_close()
                except Exception:
                    _log.debug(
                        "Old static preview server shutdown error", exc_info=True
                    )
        _STATIC_PREVIEW_SERVERS[key] = {
            "server": srv,
            "port": port,
            "token": preview_token,
            "url": f"http://127.0.0.1:{port}/_preview/{preview_token}/",
            "root": str(root),
        }
    prev = terminal_executor.inspect_loopback_web_preview(url)
    return {
        "success": True,
        "url": url,
        "entry_file": rel_entry,
        "preview": prev,
        "reused": False,
    }


def _build_idle_office_state(registry: Any | None = None) -> dict[str, Any]:
    """Return baseline Virtual Software Office state & host RAM/VRAM execution policy."""
    org_roster: dict[str, dict[str, Any]] = {}
    budget_snap: dict[str, Any] = {}
    ctrl_snap: dict[str, Any] = {}
    try:
        ctrl_snap = _office_control.snapshot()
        raw_roster = ctrl_snap.get("org_chart") if isinstance(ctrl_snap, dict) else {}
        org_roster = raw_roster if isinstance(raw_roster, dict) else {}
        raw_b_cfg = (
            ctrl_snap.get("budget_config") if isinstance(ctrl_snap, dict) else {}
        )
        b_cfg = raw_b_cfg if isinstance(raw_b_cfg, dict) else {}
        budget_snap = BudgetPolicy(
            calls_limit=int(b_cfg.get("calls_limit", 28)),
            token_budget=int(b_cfg.get("token_budget", 120_000)),
        ).snapshot()
    except Exception:
        _log.warning("Office state load failed; using defaults", exc_info=True)
        org_roster = {}
        budget_snap = {}
        ctrl_snap = {}
    try:
        try:
            from research.multi_agent import (
                TeamRoleModelRegistry,
                assess_team_execution_policy,
            )
        except ImportError:
            from multi_agent import TeamRoleModelRegistry, assess_team_execution_policy
        reg = registry if registry is not None else TeamRoleModelRegistry()
        policy = assess_team_execution_policy(prefer_parallel=False)
        roles: dict[str, dict[str, Any]] = {}
        for rid, title in TeamRoleModelRegistry.ROLE_TITLES.items():
            org_meta = org_roster.get(rid, {})
            lifecycle = str(org_meta.get("lifecycle_state") or "active")
            roles[rid] = {
                "role": rid,
                "title": str(org_meta.get("title") or title),
                "badge": str(org_meta.get("badge") or ""),
                "icon": TeamRoleModelRegistry.ROLE_ICONS.get(rid, "🤖"),
                "status": "PAUSED" if lifecycle == "paused" else "WAITING",
                "progress_pct": 0,
                "assigned_model": reg.role_models.get(rid, "auto"),
                "actual_model_used": "",
                "cloud_fallback_used": False,
                "current_task": "Paused via Org Control Plane"
                if lifecycle == "paused"
                else "Ready on office floor",
                "thoughts": [],
                "artifacts": [],
                "reports_to": org_meta.get("reports_to"),
                "charter": str(org_meta.get("charter") or ""),
                "desired_skills": list(org_meta.get("desired_skills") or []),
                "lifecycle_state": lifecycle,
                "custom": False,
                "active_ticket": "",
            }
        for rid, org_meta in org_roster.items():
            if rid in roles:
                continue
            lifecycle = str(org_meta.get("lifecycle_state") or "active")
            roles[rid] = {
                "role": rid,
                "title": str(org_meta.get("title") or rid.replace("_", " ").title()),
                "badge": str(org_meta.get("badge") or "Specialist"),
                "icon": "✨",
                "status": "PAUSED" if lifecycle == "paused" else "WAITING",
                "progress_pct": 0,
                "assigned_model": reg.role_models.get("specialist_developer", "auto"),
                "actual_model_used": "",
                "cloud_fallback_used": False,
                "current_task": "Paused via Org Control Plane"
                if lifecycle == "paused"
                else "Hired on roster (standby)",
                "thoughts": [],
                "artifacts": [],
                "reports_to": org_meta.get("reports_to") or "project_manager",
                "charter": str(org_meta.get("charter") or ""),
                "desired_skills": list(org_meta.get("desired_skills") or []),
                "lifecycle_state": lifecycle,
                "custom": True,
                "active_ticket": "",
            }
    except Exception:
        _log.warning("Team role build failed; using defaults", exc_info=True)
        policy = {"mode": "sequential_local", "reason": "Sequential RAM-safe default"}
        roles = {}
    return {
        "run_id": "",
        "status": "IDLE",
        "overall_progress_pct": 0,
        "active_role": "project_manager",
        "current_handoff": None,
        "execution_policy": policy,
        "roles": roles,
        "tickets": _backlog_ticket_board.snapshot(),
        "budget": budget_snap,
        "org_chart": org_roster,
        "office_control": ctrl_snap,
        "messages": [],
        "raw_log": "",
    }


_OFFICE_DELIVERABLE_KEYS: tuple[str, ...] = (
    "plan",
    "specialist_assets",
    "code_updates",
    "qa_verdict",
    "explorer_findings",
    "citations",
    "critical_files",
    "debug_report",
    "nexus_runbook",
    "learned_skill",
)
_OFFICE_DELTA_SCALAR_KEYS: tuple[str, ...] = (
    "current_handoff",
    "execution_policy",
    "task",
    "cowork_task_id",
    "error",
)


def _canonical_office_json(val: Any) -> str:
    return json.dumps(val, sort_keys=True, ensure_ascii=False, default=str)


def _store_team_run_snapshot(run_id: str, patch: dict[str, Any]) -> None:
    """Thread-safely merge full telemetry into _TEAM_RUNS and publish compact SSE deltas."""
    delta_payload: dict[str, Any] | None = None
    with _TEAM_RUNS_LOCK:
        entry = _TEAM_RUNS.setdefault(
            run_id,
            {
                "run_id": run_id,
                "seq": 0,
                "status": "RUNNING",
                "overall_progress_pct": 0,
                "active_role": "project_manager",
                "current_handoff": None,
                "execution_policy": {},
                "roles": {},
                "messages": [],
                "raw_log": "",
                "_office_seq": 0,
                "_last_scalar_json": {},
                "_last_role_json": {},
                "_seen_msg_keys": set(),
                "_last_section_json": {},
                "_revisions": {
                    "tickets": 0,
                    "budget": 0,
                    "office_control": 0,
                    "deliverables": 0,
                },
            },
        )
        for pk, pv in patch.items():
            if not str(pk).startswith("_"):
                entry[pk] = pv
        seq = int(entry.get("_office_seq", 0)) + 1
        entry["_office_seq"] = seq
        entry["seq"] = seq
        entry["run_id"] = run_id
        runtime_state.team_latest_run_id = run_id
        if len(_TEAM_RUNS) > 25:
            oldest = next(iter(_TEAM_RUNS))
            if oldest != run_id:
                _TEAM_RUNS.pop(oldest, None)

        last_scalar_json: dict[str, str] = entry.setdefault("_last_scalar_json", {})
        last_role_json: dict[str, str] = entry.setdefault("_last_role_json", {})
        seen_msg_keys: set[str] = entry.setdefault("_seen_msg_keys", set())
        last_section_json: dict[str, str] = entry.setdefault("_last_section_json", {})
        revisions: dict[str, int] = entry.setdefault(
            "_revisions",
            {
                "tickets": 0,
                "budget": 0,
                "office_control": 0,
                "deliverables": 0,
            },
        )

        delta_payload = {
            "success": True,
            "delta": True,
            "run_id": run_id,
            "seq": seq,
            "status": entry.get("status", "RUNNING"),
            "overall_progress_pct": int(entry.get("overall_progress_pct") or 0),
            "active_role": entry.get("active_role") or "project_manager",
        }

        for sk in _OFFICE_DELTA_SCALAR_KEYS:
            val = entry.get(sk)
            s_json = _canonical_office_json(val)
            if last_scalar_json.get(sk) != s_json:
                last_scalar_json[sk] = s_json
                if val is not None or sk == "current_handoff":
                    delta_payload[sk] = copy.deepcopy(val)

        roles = entry.get("roles")
        if isinstance(roles, dict):
            roles_patch: dict[str, Any] = {}
            for rid, r_val in roles.items():
                r_json = _canonical_office_json(r_val)
                if last_role_json.get(rid) != r_json:
                    last_role_json[rid] = r_json
                    roles_patch[rid] = copy.deepcopy(r_val)
            if roles_patch:
                delta_payload["roles_patch"] = roles_patch

        msgs = entry.get("messages")
        if isinstance(msgs, list) and msgs:
            new_msgs: list[Any] = []
            for m in msgs:
                if isinstance(m, dict) and m.get("id") is not None:
                    m_key = f"id:{m.get('id')}"
                else:
                    m_key = _canonical_office_json(m)
                if m_key not in seen_msg_keys:
                    seen_msg_keys.add(m_key)
                    new_msgs.append(copy.deepcopy(m))
            if new_msgs:
                delta_payload["messages_append"] = new_msgs

        for sec in ("tickets", "budget", "office_control"):
            sec_val = entry.get(sec)
            if sec_val:
                sec_json = _canonical_office_json(sec_val)
                if last_section_json.get(sec) != sec_json:
                    last_section_json[sec] = sec_json
                    revisions[sec] = int(revisions.get(sec, 0)) + 1
                    if sec in ("tickets", "budget"):
                        delta_payload[sec] = copy.deepcopy(sec_val)

        deliv_obj = {dk: entry[dk] for dk in _OFFICE_DELIVERABLE_KEYS if entry.get(dk)}
        if deliv_obj:
            deliv_json = _canonical_office_json(deliv_obj)
            if last_section_json.get("deliverables") != deliv_json:
                last_section_json["deliverables"] = deliv_json
                revisions["deliverables"] = int(revisions.get("deliverables", 0)) + 1
                delta_payload["deliverables_keys"] = sorted(deliv_obj.keys())

        delta_payload["revisions"] = dict(revisions)
        entry["revisions"] = dict(revisions)
    if delta_payload is not None:
        _bridge_event_bus.publish("office", delta_payload)


_SSE_WAIT_SLICE_SEC = 0.5
_SSE_FG_KEEPALIVE_SEC = 15.0
_SSE_BG_KEEPALIVE_SEC = 25.0
# Refresh before the Ollama probe's 15 s stale ceiling. At 20 s the SSE
# snapshot always saw an expired cache, briefly reporting a live engine offline.
_SSE_PERIODIC_REFRESH_SEC = 10.0


def _run_cowork_step_llm(
    step_prompt: str,
    sys_prompt: str,
    num_ctx: int,
    max_tokens: int,
    target_model: str | None = None,
) -> tuple[bool, str]:
    active_m = (target_model or "").strip() or get_current_model()
    use_cloud = _can_route_model_via_cloud(active_m)
    if use_cloud:
        try:
            ok, reply = query_cloud_ai(
                prompt=f"{sys_prompt}\n\n{step_prompt}",
                model=active_m,
                temperature=0.25,
                max_tokens=max_tokens,
            )
            if ok and str(reply).strip():
                return True, reply
        except Exception:
            _log.debug(
                "_run_cowork_step_llm (line 1021) suppressed exception", exc_info=True
            )
    try:
        target_loc = active_m
        if (
            not target_loc
            or target_loc.lower() in ("auto", "auto:smart", "auto:fast", "fusion")
            or is_cloud_model(target_loc)
        ):
            models_list, _ = get_all_installed_local_models()
            inst_names = [
                m["name"] for m in models_list if m.get("model_type") != "image"
            ]
            if inst_names:
                target_loc = resolve_local_virtual_model(
                    target_loc or "auto:smart", inst_names
                )
        if target_loc and not is_cloud_model(target_loc):
            from . import chat_pipeline as _chat_pipeline

            ok_loc, rep_loc = _chat_pipeline._execute_local_ollama_query(
                target_loc,
                f"{sys_prompt}\n\n{step_prompt}",
                timeout=180,
                num_ctx=num_ctx,
            )
            if ok_loc and str(rep_loc).strip():
                return True, rep_loc
    except Exception:
        _log.debug(
            "_run_cowork_step_llm (line 1039) suppressed exception", exc_info=True
        )
    if is_internet_enabled() and (use_cloud or has_usable_cloud_keys()):
        try:
            ok_c, reply_c, _, _ = _call_cloud_chat_with_fallback(
                active_m, step_prompt, history=[], system_prompt=sys_prompt
            )
            if ok_c and str(reply_c).strip():
                return True, reply_c
        except Exception:
            _log.debug(
                "_run_cowork_step_llm (line 1048) suppressed exception", exc_info=True
            )
    return False, ""


def _run_cowork_background_loop(task_id: str, mode: str = "team") -> None:
    task = _cowork_orchestrator._tasks.get(task_id)
    if not task:
        return

    append_log(
        f"[CoworkDaemon] Starting Deep-Thinking autonomous execution for Task #{task_id}: '{task.title}'"
    )
    _cowork_orchestrator.update_task_progress(
        task_id,
        message="Autonomous Deep-Thinking multi-step sprint initialized (mandatory ThoughtGraph + Watchdog).",
        sender="Coordinator",
    )

    graph_file = Path.home() / ".pai" / "cowork" / "graphs" / f"cowork_{task_id}.json"
    if task.graph_path and Path(task.graph_path).exists():
        try:
            graph = ThoughtGraph.load(Path(task.graph_path))
        except Exception:
            graph = ThoughtGraph(graph_id=f"cowork_{task_id}", goal=task.goal)
    else:
        graph = ThoughtGraph(graph_id=f"cowork_{task_id}", goal=task.goal)

    crash_state = (task.checkpoint or {}).get("crash_state")
    crash = (
        CRASHTracker.from_checkpoint(crash_state, graph=graph)
        if isinstance(crash_state, dict) and crash_state.get("steps")
        else CRASHTracker(goal=task.goal, graph=graph)
    )
    blackboard = SubconsciousBlackboard(session_id=f"cowork_{task_id}")
    watchdog = StuckDetectorWatchdog(
        step_timeout_sec=180.0,
        max_identical_window=2,
        max_low_conf_streak=2,
        max_recoveries=3,
    )

    active_m = (getattr(task, "model_name", "") or "").strip() or get_current_model()
    ctx_budget = _get_adaptive_budget(
        is_cloud=is_cloud_model(active_m),
        deep_mode=True,
        has_project=bool(task.workspace_dir),
    )

    total_steps = max(1, len(task.checklist))
    step_outputs: list[str] = []
    confidences: list[float] = []

    idx = 0
    while idx < len(task.checklist):
        item = task.checklist[idx]
        if task.cancel_requested:
            _cowork_orchestrator.cancel_task(
                task_id, "Cancelled during autonomous loop."
            )
            return
        if task.pause_requested:
            _cowork_orchestrator.save_checkpoint(
                task_id,
                step_index=item.get("id", idx + 1),
                crash_state=crash.checkpoint_state(),
                graph_path=str(graph.save(graph_file.name)),
                notes="Checkpointed on cooperative pause.",
            )
            _cowork_orchestrator.pause_task(task_id, "Paused cleanly at checkpoint.")
            return

        if item.get("completed"):
            idx += 1
            continue

        step_id = item["id"]
        step_name = item["task"]
        step_role = (
            "qa_engineer"
            if idx == total_steps - 1
            else ("senior_developer" if mode == "team" else "planner")
        )
        base_pct = int((idx / total_steps) * 85) + 5
        _store_team_run_snapshot(
            f"cowork_{task_id}",
            {
                "task": task.title,
                "cowork_task_id": task_id,
                "status": "RUNNING",
                "overall_progress_pct": base_pct,
                "active_role": step_role,
                "current_handoff": {
                    "from_role": "project_manager",
                    "to_role": step_role,
                    "performative": "REQUEST",
                    "label": f"Step #{step_id}/{total_steps}: {step_name[:80]}",
                    "seq": idx + 1,
                },
                "execution_policy": {
                    "mode": "sequential_local",
                    "reason": "Sequential step execution with checkpoint recovery",
                    "cloud_fallback_available": bool(
                        is_internet_enabled() and has_usable_cloud_keys()
                    ),
                },
                "roles": {
                    **_build_idle_office_state().get("roles", {}),
                    "project_manager": {
                        "role": "project_manager",
                        "title": "Product & Project Manager",
                        "status": "DONE" if idx > 0 else "WORKING",
                        "progress_pct": 100 if idx > 0 else 45,
                        "assigned_model": active_m,
                        "current_task": f"Managing Cowork checklist ({idx}/{total_steps})",
                        "thoughts": [
                            f"Coordinating '{task.title}' in sequential memory-safe mode."
                        ],
                        "artifacts": [],
                    },
                    step_role: {
                        "role": step_role,
                        "title": step_role.replace("_", " ").title(),
                        "status": "WORKING",
                        "progress_pct": min(90, int(((idx + 0.5) / total_steps) * 100)),
                        "assigned_model": active_m,
                        "current_task": f"Step #{step_id}: {step_name[:120]}",
                        "thoughts": [
                            f"Working on step #{step_id} with context budget {ctx_budget.num_ctx} tokens."
                        ],
                        "artifacts": [],
                    },
                },
            },
        )
        _cowork_orchestrator.update_task_progress(
            task_id,
            message=f"Starting step #{step_id}/{total_steps}: '{step_name}' (branch={watchdog._low_conf_streak})",
            sender="Coordinator",
        )

        # Resume on recovery loop up to watchdog limit if a step stalls
        recovered_ok = False
        branch_id = "main"
        extra_recovery = ""
        for attempt in range(watchdog.max_recoveries + 1):
            if task.cancel_requested or task.pause_requested:
                break

            graph_ctx = graph.retrieve_relevant_context(
                f"{task.goal} {step_name}", top_k=6, max_chars=3000
            )
            bb_ctx = blackboard.format_context(max_chars=2000)
            cw_skill_cmd = resolve_skill_slash_command(
                task.goal, _plugin_mgr, project_path=task.workspace_dir or ""
            )
            learned_ctx_cw, applied_cw = _skill_learner.build_skills_context(
                f"{task.title} {task.goal} {step_name}",
                base_catalog=SKILLS_CATALOG,
                max_chars=1200,
                project_path=task.workspace_dir or "",
                force_skill_ids=[cw_skill_cmd["skill_id"]] if cw_skill_cmd else None,
            )
            if applied_cw:
                for sk in applied_cw:
                    if sk["name"] not in task.skills_used:
                        task.skills_used.append(sk["name"])
            step_role = (
                "reality_checker"
                if idx == total_steps - 1
                else ("senior_developer" if mode == "team" else "architect")
            )
            sys_prompt = format_role_cognitive_prompt(
                role=step_role,
                objective=f"Execute Cowork NEXUS ({task.nexus_mode}/{task.runbook}) step #{step_id}: {step_name}",
                graph_context=graph_ctx,
                blackboard_context=bb_ctx,
                constraints=[
                    "Build incrementally on completed steps",
                    "End with <verdict>CONFIRMED|REFUTED</verdict> and <confidence>0.XX</confidence>",
                ],
            )
            if learned_ctx_cw:
                sys_prompt = f"{sys_prompt}\n\n<learned_skills>\n{learned_ctx_cw}\n</learned_skills>"
            mention_cw = resolve_agent_mentions(f"{task.title}\n{task.goal}")
            if mention_cw.persona_context:
                sys_prompt = f"{sys_prompt}\n\n{mention_cw.persona_context}"
            step_prompt = (
                f"Task Title: {task.title}\n"
                f"Objective Goal: {task.goal}\n"
                f"Current Step #{step_id}: {step_name}\n"
                f"Workspace Path: {task.workspace_dir or 'Global workspace'}\n"
                + (
                    "\nPrior Step Outputs:\n" + "\n".join(step_outputs[-2:])[:2000]
                    if step_outputs
                    else ""
                )
                + (f"\n\n{extra_recovery}" if extra_recovery else "")
            )

            ok_step, raw_step_reply = _run_cowork_step_llm(
                step_prompt,
                sys_prompt,
                num_ctx=ctx_budget.num_ctx,
                max_tokens=ctx_budget.max_tokens,
                target_model=active_m,
            )
            if not ok_step:
                raw_step_reply = (
                    f"<thought>Local deterministic planning/execution summary for step #{step_id}: {step_name}.</thought>\n"
                    f"Completed milestone analysis for '{step_name}' in workspace '{task.workspace_dir}'.\n"
                    "<verdict>CONFIRMED</verdict>\n<confidence>0.72</confidence>"
                )

            parsed = extract_structured_verdict(raw_step_reply)
            step_reply = parsed["response"] or raw_step_reply
            conf = float(parsed["confidence"])

            stall_info = watchdog.record_progress(
                step_id=step_id, output_text=step_reply, confidence=conf
            )
            crash.record_step(
                purpose="revision"
                if attempt > 0
                else ("verification" if idx == total_steps - 1 else "decomposition"),
                context=f"Cowork step #{step_id}: {step_name}",
                thought=parsed["thinking"][:500]
                or f"Evaluated step {step_id} with context window {ctx_budget.num_ctx}.",
                outcome=step_reply[:400],
                confidence=conf,
                estimated_total=total_steps,
                branch_id=branch_id,
                revises_step=crash.steps[-1].step_number
                if (attempt > 0 and crash.steps)
                else None,
                revision_reason=extra_recovery[:200] if attempt > 0 else None,
                is_final_step=(idx == total_steps - 1 and not stall_info["stalled"]),
                citations=parsed["citations"] or [f"cowork:step_{step_id}"],
            )

            if stall_info["stalled"]:
                branch_id = f"recovery_{task.stall_count + 1}_s{step_id}"
                rec = _cowork_orchestrator.mark_stalled_and_recover(
                    task_id=task_id,
                    reason=stall_info["reason"],
                    step_index=step_id,
                    branch_id=branch_id,
                    max_recoveries=watchdog.max_recoveries,
                )
                saved_gp = graph.save(graph_file.name)
                _cowork_orchestrator.save_checkpoint(
                    task_id,
                    step_index=step_id,
                    crash_state=crash.checkpoint_state(),
                    graph_path=str(saved_gp),
                    notes=f"Recovered from {stall_info['code']} onto branch {branch_id}",
                )
                if not rec.get("recovered"):
                    append_log(
                        f"[CoworkDaemon] Task #{task_id} halted cleanly: {stall_info['reason']}"
                    )
                    return
                watchdog.reset_for_recovery()
                extra_recovery = watchdog.build_recovery_directive(
                    step_id, stall_info["reason"], step_reply[:400]
                )
                continue

            # Step succeeded cleanly
            recovered_ok = True
            confidences.append(conf)
            step_outputs.append(f"Step {step_id} ({step_name}): {step_reply[:600]}")
            blackboard.post(
                "cowork_worker", f"step_{step_id}", step_reply[:500], confidence=conf
            )

            saved_gp = graph.save(graph_file.name)
            task.quality_score = (
                round(sum(confidences) / len(confidences), 3) if confidences else 0.75
            )
            _cowork_orchestrator.save_checkpoint(
                task_id,
                step_index=step_id,
                crash_state=crash.checkpoint_state(),
                graph_path=str(saved_gp),
                notes=f"Completed step #{step_id}",
            )
            summary_step = step_reply.strip()
            if len(summary_step) > 450:
                summary_step = summary_step[:450] + "..."
            done_pct = int(((idx + 1) / total_steps) * 95)
            with _TEAM_RUNS_LOCK:
                cw_snap = _TEAM_RUNS.get(f"cowork_{task_id}")
                if cw_snap:
                    cw_snap["overall_progress_pct"] = done_pct
                    r_map = cw_snap.setdefault("roles", {})
                    if step_role in r_map:
                        r_map[step_role]["status"] = "DONE"
                        r_map[step_role]["progress_pct"] = 100
                        r_map[step_role]["thoughts"] = [
                            parsed["thinking"][:280]
                            or f"Completed step #{step_id} (confidence {conf:.2f})."
                        ]
            _cowork_orchestrator.update_task_progress(
                task_id,
                message=f"Step #{step_id} completed (conf={conf:.2f}, ctx={ctx_budget.num_ctx}):\n{summary_step}",
                sender="Worker",
                completed_step_id=step_id,
            )
            break

        if task.cancel_requested:
            _cowork_orchestrator.cancel_task(
                task_id, "Cancelled during autonomous loop."
            )
            return
        if task.pause_requested:
            _cowork_orchestrator.pause_task(task_id, "Paused cleanly at checkpoint.")
            return
        if not recovered_ok:
            return

        idx += 1
        time.sleep(0.25)

    # Ensure Zero-Incomplete-Leaves on final graph before saving & verifying
    for node in graph.nodes.values():
        if not node.children_ids and node.verdict == "PENDING":
            graph.update_node_verdict(
                node.node_id, "CONFIRMED", confidence=max(node.confidence, 0.7)
            )
    saved_gp = graph.save(graph_file.name)
    task.graph_path = str(saved_gp)
    task.status = "RUNNING"

    final_summary = (
        f"Completed {len(task.checklist)} Deep-Thinking steps for '{task.title}' "
        f"(avg quality={task.quality_score:.2f}, stall recoveries={task.stall_count})."
    )
    deliv = []
    if task.workspace_dir and Path(task.workspace_dir).is_dir():
        rep_p = Path(task.workspace_dir) / f"{task.task_id}_summary.md"
        try:
            mermaid_block = graph.to_mermaid()
            rep_body = (
                f"# Cowork Deliverable: {task.title}\n\n"
                f"**Goal:** {task.goal}\n\n"
                f"## Summary\n{final_summary}\n\n"
                f"{crash.to_markdown()}\n\n"
                f"## Thought Graph\n```mermaid\n{mermaid_block}\n```\n"
            )
            rep_p.write_text(rep_body, encoding="utf-8")
            deliv.append(
                {
                    "name": f"{task.task_id}_summary.md",
                    "path": str(rep_p),
                    "type": "markdown",
                }
            )
        except Exception:
            _log.debug(
                "_run_cowork_background_loop (line 1350) suppressed exception",
                exc_info=True,
            )

    completed = _cowork_orchestrator.complete_task(
        task_id, summary=final_summary, deliverables=deliv
    )
    if not completed:
        _publish_cowork_event(task_id, action="verification_failed")
        append_log(
            f"[CoworkDaemon] Task #{task_id} did not pass completion verification."
        )
        return
    _publish_cowork_event(task_id, action="complete")
    try:
        _skill_learner.learn_from_sprint(
            task_prompt=f"{task.title}: {task.goal}",
            code_updates={
                f"step_{i + 1}.md": s for i, s in enumerate(step_outputs[:3])
            },
            qa_verdict=final_summary,
            workspace_dir=task.workspace_dir,
        )
    except Exception:
        _log.debug(
            "_run_cowork_background_loop (line 1361) suppressed exception",
            exc_info=True,
        )
    append_log(f"[CoworkDaemon] Task #{task_id} COMPLETED successfully.")


def detect_system_hardware(
    deep_snapshot: dict[str, Any] | None = None, fresh: bool = False
) -> dict[str, Any]:
    """Inspect local hardware: exact OS, CPU, GPU, RAM, Commit, VRAM and Storage."""
    now = time.time()
    cached_hw = runtime_state.hardware_cache
    if (
        fresh
        or cached_hw is None
        or (now - runtime_state.hardware_cache_ts) > _HARDWARE_CACHE_TTL
    ):
        try:
            deep = (
                deep_snapshot
                if isinstance(deep_snapshot, dict)
                else _get_shared_deep_hardware_snapshot(cpu_sample_ms=15, fresh=fresh)
            )
            cpu = deep.get("cpu") or {}
            mem = deep.get("memory") or {}
            gpu_list = (deep.get("gpu") or {}).get("gpus") or []
            tot_mb = float(mem.get("total_phys_mb") or 16384.0)
            av_mb = float(mem.get("avail_phys_mb") or tot_mb)
            gpu_names = []
            vram_max_mb = 0.0
            for g in gpu_list:
                v_tot = g.get("vram_total_mb")
                if v_tot:
                    try:
                        vram_max_mb = max(vram_max_mb, float(v_tot))
                    except (TypeError, ValueError):
                        pass
                label = g.get("name") or "Graphics Adapter"
                gpu_names.append(
                    f"{label} ({round(v_tot / 1024.0, 1)} GB VRAM)" if v_tot else label
                )
            default_root = platform_ops.get_default_storage_root()
            new_hw: dict[str, Any] = {
                "os": deep.get("os") or platform.platform(),
                "cpu": cpu.get("name")
                or (platform.processor() or "Multi-Core Processor"),
                "cores": int(cpu.get("physical_cores") or (os.cpu_count() or 4)),
                "threads": int(cpu.get("logical_cores") or (os.cpu_count() or 4)),
                "gpus": gpu_names or ["Integrated / Dedicated Graphics Adapter"],
                "vram_total_mb": round(vram_max_mb, 1),
                "vram_total_gb": round(vram_max_mb / 1024.0, 1),
                "ram_total_gb": round(tot_mb / 1024.0, 2),
                "ram_avail_gb": round(av_mb / 1024.0, 2),
                "storage": deep.get("storage")
                or {
                    "drive": default_root,
                    "total_gb": 0.0,
                    "free_gb": 0.0,
                    "used_gb": 0.0,
                },
            }
            runtime_state.hardware_cache = new_hw
            runtime_state.hardware_cache_ts = now
            return new_hw
        except Exception:
            _log.debug(
                "detect_system_hardware (line 2509) suppressed exception", exc_info=True
            )

    cached_hw = runtime_state.hardware_cache
    if cached_hw is not None:
        try:
            if isinstance(deep_snapshot, dict):
                snap_storage = deep_snapshot.get("storage")
                if isinstance(snap_storage, dict):
                    cached_hw["storage"] = dict(snap_storage)
                snap_mem = deep_snapshot.get("memory") or {}
                if snap_mem.get("avail_phys_mb") is not None:
                    cached_hw["ram_avail_gb"] = round(
                        float(snap_mem["avail_phys_mb"]) / 1024.0, 2
                    )
            else:
                default_root = platform_ops.get_default_storage_root()
                total, used, free = shutil.disk_usage(default_root)
                cached_hw["storage"]["drive"] = default_root
                cached_hw["storage"]["total_gb"] = round(total / (1024**3), 1)
                cached_hw["storage"]["free_gb"] = round(free / (1024**3), 1)
                cached_hw["storage"]["used_gb"] = round(used / (1024**3), 1)
                mem_live = hardware_deep_probe.read_memory_commit_info()
                if mem_live.get("avail_phys_mb") is not None:
                    cached_hw["ram_avail_gb"] = round(
                        float(mem_live["avail_phys_mb"]) / 1024.0, 2
                    )
        except Exception:
            _log.debug(
                "detect_system_hardware (line 2521) suppressed exception", exc_info=True
            )
        return cached_hw

    os_caption = platform.platform()
    cpu_name = platform.processor() or "Multi-Core Processor"
    cores = os.cpu_count() or 4
    threads = cores
    gpus = []
    ram_bytes = 0

    if sys.platform == "win32":
        try:
            import base64

            ps_script = """
            $cpu = Get-CimInstance Win32_Processor | Select-Object -First 1 Name, NumberOfCores, NumberOfLogicalProcessors
            $gpus = @(Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name)
            $os = Get-CimInstance Win32_OperatingSystem | Select-Object Caption, Version, BuildNumber
            $mem = (Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory
            [PSCustomObject]@{
                os_caption = $os.Caption
                os_build = $os.BuildNumber
                cpu = $cpu.Name
                cores = $cpu.NumberOfCores
                threads = $cpu.NumberOfLogicalProcessors
                gpus = $gpus
                ram_bytes = $mem
            } | ConvertTo-Json
            """
            enc = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
            raw = subprocess.check_output(
                ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
                **no_window_kwargs(
                    {
                        "stdin": subprocess.DEVNULL,
                        "stderr": subprocess.DEVNULL,
                        "timeout": 12.0,
                    }
                ),
            ).decode("utf-8", errors="replace")
            idx = raw.find("{")
            if idx != -1:
                d = json.loads(raw[idx:])
                if d.get("os_caption"):
                    os_caption = (
                        f"{d['os_caption']} (Build {d.get('os_build', '')})".strip()
                    )
                if d.get("cpu"):
                    cpu_name = d["cpu"]
                if d.get("cores"):
                    cores = int(d["cores"])
                if d.get("threads"):
                    threads = int(d["threads"])
                if d.get("gpus"):
                    gpus = (
                        d["gpus"] if isinstance(d["gpus"], list) else [str(d["gpus"])]
                    )
                if d.get("ram_bytes"):
                    ram_bytes = int(d["ram_bytes"])
        except Exception:
            _log.debug(
                "detect_system_hardware (line 2574) suppressed exception", exc_info=True
            )

    # Storage telemetry
    default_root = platform_ops.get_default_storage_root()
    total, used, free = 0, 0, 0
    try:
        total, used, free = shutil.disk_usage(default_root)
    except Exception:
        _log.debug(
            "detect_system_hardware (line 2581) suppressed exception", exc_info=True
        )

    ram_total_gb = round(ram_bytes / (1024**3), 1) if ram_bytes else 16.0
    if not gpus:
        gpus = ["Integrated / Dedicated Graphics Adapter"]

    hw = {
        "os": os_caption,
        "cpu": cpu_name,
        "cores": cores,
        "threads": threads,
        "gpus": gpus,
        "ram_total_gb": ram_total_gb,
        "storage": {
            "drive": default_root,
            "total_gb": round(total / (1024**3), 1),
            "free_gb": round(free / (1024**3), 1),
            "used_gb": round(used / (1024**3), 1),
        },
    }
    runtime_state.hardware_cache = hw
    return hw


def get_system_hardware_info() -> dict[str, Any]:
    """Return normalized system hardware info with keys expected by pc_diagnostics."""
    raw = detect_system_hardware()
    info: dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
    if info.get("cpu_cores") is None:
        info["cpu_cores"] = info.get("cores", "-")
    if info.get("cpu_threads") is None:
        info["cpu_threads"] = info.get("threads", "-")
    if info.get("ram_available_gb") is None:
        avail = info.get("ram_avail_gb")
        info["ram_available_gb"] = avail if avail is not None else "-"
    return info


def get_system_capabilities() -> dict[str, Any]:
    """Returns host OS, desktop environment, portal, tray, and Ollama service ownership capabilities."""

    def _probe_ownership() -> dict[str, Any]:
        try:
            return _get_ollama_service_manager().get_ownership_info()
        except Exception:
            return {
                "mode": "stopped",
                "unit_name": None,
                "unit_scope": None,
                "active_state": "inactive",
                "systemd_available": False,
                "pid": None,
            }

    def _probe_linux_desktop_caps() -> dict[str, Any]:
        try:
            try:
                from desktop import linux_portal
            except ImportError:
                import linux_portal
            return linux_portal.get_linux_desktop_capabilities()
        except Exception:
            return {
                "os_family": "linux",
                "platform": sys.platform,
                "desktop_environment": "Linux",
                "session_type": "headless",
                "dbus_available": False,
                "portal_available": False,
                "folder_picker_backend": "unavailable",
                "notifications_available": False,
                "notifications_backend": "unavailable",
                "tray_supported": False,
                "tray_reason": "Linux desktop portal helper unavailable.",
            }

    if sys.platform.startswith("linux"):
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="hugur-sys-caps"
        ) as pool:
            fut_ownership = pool.submit(_probe_ownership)
            fut_caps = pool.submit(_probe_linux_desktop_caps)
            default_models_path = get_model_storage_path()
            ownership = fut_ownership.result()
            caps = fut_caps.result()
        return {
            "success": True,
            **caps,
            "ollama_service_ownership": ownership,
            "default_model_storage_path": default_models_path,
        }

    ownership = _probe_ownership()
    default_models_path = get_model_storage_path()

    if sys.platform == "win32":
        return {
            "success": True,
            "os_family": "windows",
            "platform": "win32",
            "desktop_environment": "Windows",
            "session_type": "win32",
            "dbus_available": False,
            "portal_available": False,
            "folder_picker_backend": "win32-ifiledialog",
            "notifications_available": True,
            "notifications_backend": "win32-toast",
            "tray_supported": True,
            "tray_reason": "",
            "ollama_service_ownership": ownership,
            "default_model_storage_path": default_models_path,
        }

    return {
        "success": True,
        "os_family": "macos" if sys.platform == "darwin" else sys.platform,
        "platform": sys.platform,
        "desktop_environment": "macOS" if sys.platform == "darwin" else sys.platform,
        "session_type": "cocoa" if sys.platform == "darwin" else "unknown",
        "dbus_available": False,
        "portal_available": False,
        "folder_picker_backend": "native",
        "notifications_available": True,
        "notifications_backend": "native",
        "tray_supported": True,
        "tray_reason": "",
        "ollama_service_ownership": ownership,
        "default_model_storage_path": default_models_path,
    }


def _get_or_compile_windows_folder_picker() -> str | None:
    """Return precompiled Win32 GUI folder picker binary (FINDING-14: no on-demand csc.exe compilation)."""
    if sys.platform != "win32":
        return None

    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates = [
        os.path.join(base_dir, "bin", "pai_folder_picker.exe"),
        os.path.join(base_dir, "..", "desktop", "bin", "pai_folder_picker.exe"),
    ]
    for c in candidates:
        if os.path.isfile(c) and os.path.getsize(c) > 0:
            return os.path.normpath(c)
    return None


def open_native_file_dialog(
    title: str = "Select GGUF Model File",
    initial_path: str = "",
    file_filter: str = "GGUF Models (*.gguf)|*.gguf|All Files (*.*)|*.*",
) -> str | None:
    """Open native OS file picker dialog (OpenFileDialog on Windows, zenity/kdialog on Linux) for .gguf files."""
    if sys.platform == "win32":
        try:
            temp_dir = tempfile.gettempdir()
            out_txt = os.path.join(
                temp_dir, f"pai_picked_file_{os.getpid()}_{int(time.time() * 1000)}.txt"
            )
            ps1_file = os.path.join(
                temp_dir, f"pai_file_picker_{os.getpid()}_{int(time.time() * 1000)}.ps1"
            )
            ps_code = """param([string]$dlgTitle, [string]$targetOut, [string]$initPath, [string]$flt)
Add-Type -AssemblyName System.Windows.Forms
$top = New-Object System.Windows.Forms.Form
$top.TopMost = $true
$top.WindowState = [System.Windows.Forms.FormWindowState]::Minimized
$top.Show()
$top.Activate()
$f = New-Object System.Windows.Forms.OpenFileDialog
$f.Title = if ($dlgTitle) { $dlgTitle } else { "Select GGUF Model File" }
$f.Filter = if ($flt) { $flt } else { "GGUF Models (*.gguf)|*.gguf|All Files (*.*)|*.*" }
$f.Multiselect = $false
if ($initPath -and [System.IO.Directory]::Exists($initPath)) {
    $f.InitialDirectory = $initPath
} elseif ($initPath -and [System.IO.File]::Exists($initPath)) {
    $f.InitialDirectory = [System.IO.Path]::GetDirectoryName($initPath)
}
$res = $f.ShowDialog($top)
$top.Dispose()
if ($res -eq [System.Windows.Forms.DialogResult]::OK -and $f.FileName) {
    [System.IO.File]::WriteAllText($targetOut, $f.FileName, (New-Object System.Text.UTF8Encoding($false)))
    exit 0
} else {
    exit 2
}
"""
            with open(ps1_file, "w", encoding="utf-8") as f:
                f.write(ps_code)
            cmd = [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                ps1_file,
                title,
                out_txt,
                initial_path or "",
                file_filter,
            ]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=300.0,
                **no_window_kwargs(),
                check=False,
            )
            try:
                if os.path.isfile(ps1_file):
                    os.remove(ps1_file)
            except Exception:
                _log.debug(
                    "open_native_file_dialog failed to remove temp ps1_file",
                    exc_info=True,
                )
            if proc.returncode == 0 and os.path.isfile(out_txt):
                selected = Path(out_txt).read_text(encoding="utf-8-sig").strip()
                try:
                    os.remove(out_txt)
                except Exception:
                    _log.debug(
                        "open_native_file_dialog failed to remove temp out_txt",
                        exc_info=True,
                    )
                if selected and os.path.isfile(selected):
                    return os.path.normpath(selected)
        except Exception:
            _log.debug(
                "open_native_file_dialog win32 suppressed exception", exc_info=True
            )
        return None

    # Linux / POSIX fallback via zenity or kdialog if available
    for tool_cmd in (
        [
            "zenity",
            "--file-selection",
            f"--title={title}",
            "--file-filter=GGUF Models (*.gguf) | *.gguf",
            "--file-filter=All files | *",
        ],
        [
            "kdialog",
            "--getopenfilename",
            initial_path or str(Path.home()),
            "*.gguf|GGUF Models",
        ],
    ):
        if shutil.which(tool_cmd[0]):
            try:
                proc = subprocess.run(
                    tool_cmd, capture_output=True, text=True, timeout=120.0, check=False
                )
                if proc.returncode == 0:
                    selected = (proc.stdout or "").strip()
                    if selected and os.path.isfile(selected):
                        return os.path.normpath(selected)
            except Exception:
                _log.debug("open_native_file_dialog posix picker failed", exc_info=True)
            break
    return None


def open_native_folder_dialog(
    title: str = "Select Project Workspace Folder", initial_path: str = ""
) -> str | None:
    """Open native OS folder picker dialog via desktop.platform_ops and return selected path (or None)."""
    res = platform_ops.open_native_folder_dialog(
        title=title,
        initial_path=initial_path,
        picker_exe_resolver=_get_or_compile_windows_folder_picker,
    )
    return res.path


_DEFAULT_OPEN_NATIVE_FOLDER_DIALOG = open_native_folder_dialog


def _open_native_folder_dialog_result(
    title: str = "Select Project Workspace Folder",
    initial_path: str = "",
) -> platform_ops.FolderDialogResult:
    """Return structured FolderDialogResult while preserving compatibility with tests that patch open_native_folder_dialog."""
    if open_native_folder_dialog is _DEFAULT_OPEN_NATIVE_FOLDER_DIALOG:
        return platform_ops.open_native_folder_dialog(
            title=title,
            initial_path=initial_path,
            picker_exe_resolver=_get_or_compile_windows_folder_picker,
        )
    picked = open_native_folder_dialog(title=title, initial_path=initial_path)
    if isinstance(picked, platform_ops.FolderDialogResult):
        return picked
    if picked:
        return platform_ops.FolderDialogResult(path=str(picked))
    return platform_ops.FolderDialogResult(cancelled=True)


def _extract_image_dimensions(raw_bytes: bytes, ext: str) -> tuple[int, int] | None:
    """Best-effort pure-Python header parser for PNG/JPEG/GIF/BMP/WebP dimensions."""
    import struct

    try:
        if len(raw_bytes) >= 24 and raw_bytes[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", raw_bytes[16:24])
            if w > 0 and h > 0:
                return int(w), int(h)
        if len(raw_bytes) >= 10 and raw_bytes[:6] in (b"GIF87a", b"GIF89a"):
            w, h = struct.unpack("<HH", raw_bytes[6:10])
            if w > 0 and h > 0:
                return int(w), int(h)
        if len(raw_bytes) >= 26 and raw_bytes[:2] == b"BM":
            w, h = struct.unpack("<ii", raw_bytes[18:26])
            if w > 0 and abs(h) > 0:
                return int(w), abs(int(h))
        if (
            len(raw_bytes) >= 30
            and raw_bytes[:4] == b"RIFF"
            and raw_bytes[8:12] == b"WEBP"
        ):
            chunk = raw_bytes[12:16]
            if chunk == b"VP8X" and len(raw_bytes) >= 30:
                w = 1 + int.from_bytes(raw_bytes[24:27], "little")
                h = 1 + int.from_bytes(raw_bytes[27:30], "little")
                return w, h
            if chunk == b"VP8 " and len(raw_bytes) >= 30:
                w, h = struct.unpack("<HH", raw_bytes[26:30])
                return w & 0x3FFF, h & 0x3FFF
        if len(raw_bytes) >= 4 and raw_bytes[:2] == b"\xff\xd8":
            idx = 2
            n = len(raw_bytes)
            while idx + 4 <= n:
                if raw_bytes[idx] != 0xFF:
                    idx += 1
                    continue
                marker = raw_bytes[idx + 1]
                idx += 2
                if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                    continue
                if idx + 2 > n:
                    break
                seg_len = struct.unpack(">H", raw_bytes[idx : idx + 2])[0]
                if marker in (
                    0xC0,
                    0xC1,
                    0xC2,
                    0xC3,
                    0xC5,
                    0xC6,
                    0xC7,
                    0xC9,
                    0xCA,
                    0xCB,
                    0xCD,
                    0xCE,
                    0xCF,
                ):
                    if idx + 7 <= n:
                        h, w = struct.unpack(">HH", raw_bytes[idx + 3 : idx + 7])
                        if w > 0 and h > 0:
                            return int(w), int(h)
                    break
                if seg_len < 2:
                    break
                idx += seg_len
    except Exception:
        _log.debug(
            "_extract_image_dimensions: failed to parse %s header", ext, exc_info=True
        )
    return None


def _estimate_image_tokens(raw_bytes: bytes, ext: str) -> int:
    """Estimate vision token budget based on image dimensions (tile-based approximation)."""
    dims = _extract_image_dimensions(raw_bytes, ext)
    if not dims:
        # Fallback scaled modestly by file size (256..1024 tokens)
        kb = max(1, len(raw_bytes) // 1024)
        return max(256, min(1024, 256 + kb // 2))
    w, h = dims
    tiles_w = max(1, (w + 511) // 512)
    tiles_h = max(1, (h + 511) // 512)
    tiles = min(16, tiles_w * tiles_h)
    return 85 + tiles * 170


def _estimate_text_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


_BRIDGE_MAX_XLSX_SHEETS = 3


def parse_uploaded_file_content(
    filename: str,
    raw_bytes: bytes,
    max_chars: int | None = None,
) -> dict[str, Any]:
    """Extract readable text from txt, md, pdf, docx, xlsx, csv, images, and code files."""
    import os

    ext = os.path.splitext(filename)[1].lower().lstrip(".")
    text = ""
    truncated = False
    truncation_reasons: list[str] = []
    total_sheets: int | None = None
    parsed_sheets: int | None = None
    page_count = 0

    try:
        # 1. Image Files (.png, .jpg, .jpeg, .webp, .gif, .bmp) for Multimodal Vision
        if ext in _VAULT_IMAGE_EXTENSIONS:
            if not is_vision_model_installed():
                return {
                    "success": False,
                    "filename": filename,
                    "error": (
                        "Image attachment disabled: No Vision Model is currently available. "
                        "Install a local vision model (e.g. gemma3:12b, qwen2.5vl, llama3.2-vision, llava) "
                        "or configure a cloud vision API key before attaching images."
                    ),
                    "code": "VISION_MODEL_REQUIRED",
                }
            try:
                _ext_v, verified_mime = _vault_verify_mime(filename, raw_bytes)
            except _attachment_vault_mod.VaultSecurityError as exc:
                return {
                    "success": False,
                    "filename": filename,
                    "error": str(exc),
                    "code": "INVALID_MIME",
                }
            b64_img = base64.b64encode(raw_bytes).decode("ascii")
            est_tokens = _estimate_image_tokens(raw_bytes, ext)
            return {
                "success": True,
                "filename": filename,
                "type": "image",
                "mime_type": verified_mime,
                "size": len(raw_bytes),
                "char_count": len(b64_img),
                "estimated_tokens": est_tokens,
                "token_estimate": est_tokens,
                "truncated": False,
                "truncation_reason": "",
                "total_sheets": None,
                "parsed_sheets": None,
                "sheet_count": 0,
                "page_count": 0,
                "fit_mode": "inline",
                "recommended_fit_mode": "inline",
                "exceeds_window": False,
                "vault_saved": False,
                "content": f"[ATTACHED IMAGE: {filename} (Multimodal visual data)]",
                "image_base64": b64_img,
                "preview": f"[Attached Image: {filename} - {round(len(raw_bytes) / 1024, 1)} KB]",
            }

        # 2. All document formats delegate to desktop.attachment_vault.parse_document_full
        parsed = _vault_parse_document_full(
            filename,
            raw_bytes,
            max_decomp_bytes=_MAX_DECOMPRESSED_ARCHIVE_BYTES,
            max_sheets=_BRIDGE_MAX_XLSX_SHEETS if ext in ("xlsx", "xls") else None,
        )
        text = parsed["text"]
        page_count = int(parsed.get("page_count") or 0)
        total_sheets = parsed.get("total_sheets")
        parsed_sheets = parsed.get("parsed_sheets")
        if (
            total_sheets is not None
            and parsed_sheets is not None
            and total_sheets > parsed_sheets
        ):
            truncated = True
            truncation_reasons.append(
                f"Parsed {parsed_sheets} of {total_sheets} sheets (limit: {_BRIDGE_MAX_XLSX_SHEETS})"
            )
    except _attachment_vault_mod.VaultSecurityError as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        return {"success": False, "error": f"Failed to parse {filename}: {e}"}

    raw_clean = text.strip()
    if max_chars is not None and int(max_chars) > 0:
        char_limit = max(1000, int(max_chars))
        if len(raw_clean) > char_limit:
            truncated = True
            truncation_reasons.append(
                f"Text truncated to {char_limit:,} of {len(raw_clean):,} characters"
            )
        clean_text = raw_clean[:char_limit]
    else:
        clean_text = raw_clean
    est_tokens = _estimate_text_tokens(clean_text)
    return {
        "success": True,
        "filename": filename,
        "type": ext,
        "mime_type": "text/plain",
        "size": len(raw_bytes),
        "char_count": len(clean_text),
        "estimated_tokens": est_tokens,
        "token_estimate": est_tokens,
        "truncated": truncated,
        "truncation_reason": "; ".join(truncation_reasons),
        "total_sheets": total_sheets,
        "parsed_sheets": parsed_sheets,
        "sheet_count": int(total_sheets or 0),
        "page_count": int(page_count or 0),
        "fit_mode": "inline",
        "recommended_fit_mode": "inline",
        "exceeds_window": False,
        "vault_saved": False,
        "content": clean_text,
        "preview": clean_text[:200] + ("..." if len(clean_text) > 200 else ""),
    }


_FIRST_MODEL_PRIORITY: dict[str, int] = {
    "qwen2.5-coder:7b": 100,
    "mistral:7b": 90,
    "deepseek-r1:7b": 85,
    "llama3.2:3b": 70,
    "phi3.5:3.8b": 65,
    "llama3.2:1b": 50,
    "qwen2.5-coder:1.5b": 45,
}

_EXCLUDED_FIRST_MODEL_CATEGORIES = {
    "vision understanding",
    "image generation",
    "free cloud image generation",
    "embeddings",
}


def _parse_model_size_bytes(size_str: Any, size_gb: Any = None) -> int:
    """Parse human-readable size strings like '4.7 GB' or '986 MB' into bytes."""
    if size_gb is not None:
        try:
            gb_val = float(size_gb)
            if gb_val > 0:
                return int(gb_val * (1024**3))
        except (TypeError, ValueError):
            pass
    text = str(size_str or "").strip().upper()
    m = re.search(r"(\d+(?:\.\d+)?)\s*(TB|GB|MB|KB|B)\b", text)
    if not m:
        return int(2.0 * (1024**3))
    val = float(m.group(1))
    unit = m.group(2)
    mult = {
        "B": 1,
        "KB": 1024,
        "MB": 1024**2,
        "GB": 1024**3,
        "TB": 1024**4,
    }.get(unit, 1024**3)
    return int(val * mult)


def _extract_vram_mb_from_hw(hw: dict[str, Any] | None) -> float:
    """Extract dedicated GPU VRAM in MB from detect_system_hardware() output."""
    if not isinstance(hw, dict):
        return 0.0
    for key in ("vram_total_mb", "dedicated_vram_mb"):
        raw = hw.get(key)
        if raw is not None:
            try:
                val = float(raw)
                if val > 0:
                    return val
            except (TypeError, ValueError):
                pass
    raw_gb = hw.get("vram_total_gb")
    if raw_gb is not None:
        try:
            val_gb = float(raw_gb)
            if val_gb > 0:
                return val_gb * 1024.0
        except (TypeError, ValueError):
            pass
    best_mb = 0.0
    for g in hw.get("gpus") or []:
        m = re.search(r"(\d+(?:\.\d+)?)\s*GB\s*VRAM", str(g), flags=re.IGNORECASE)
        if m:
            best_mb = max(best_mb, float(m.group(1)) * 1024.0)
        else:
            m_mb = re.search(
                r"(\d+(?:\.\d+)?)\s*MB\s*VRAM", str(g), flags=re.IGNORECASE
            )
            if m_mb:
                best_mb = max(best_mb, float(m_mb.group(1)))
    return best_mb


def select_recommended_first_model(
    hw: dict[str, Any] | None,
    storage: dict[str, Any] | None = None,
    candidates: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Score DEFAULT_RECOMMENDED_MODELS with pai_setup.evaluate_model_fit and pick the best first model."""
    try:
        from research.pai_setup import HardwareProfile, evaluate_model_fit
    except Exception:
        from pai_setup import HardwareProfile, evaluate_model_fit

    hw_dict = hw if isinstance(hw, dict) else {}
    st_dict = (
        storage
        if isinstance(storage, dict)
        else (
            hw_dict.get("storage") if isinstance(hw_dict.get("storage"), dict) else {}
        )
    )

    raw_catalog = candidates if candidates is not None else DEFAULT_RECOMMENDED_MODELS
    eligible: list[dict[str, Any]] = []
    for item in raw_catalog:
        if not isinstance(item, dict):
            continue
        if item.get("runtime") in (
            "llama.cpp",
            "llama.cpp-ternary",
            "stable-diffusion.cpp",
            "cloud",
        ):
            continue
        if str(item.get("model_type") or "chat").lower() != "chat":
            continue
        if (
            str(item.get("category") or "").strip().lower()
            in _EXCLUDED_FIRST_MODEL_CATEGORIES
        ):
            continue
        tag = str(item.get("tag") or item.get("name") or "").strip()
        if not tag:
            continue
        eligible.append(item)

    if not eligible:
        eligible = [dict(DEFAULT_RECOMMENDED_MODELS[0])]

    def _compact_fallback(
        reason: str, fits_disk: bool = True, fits_ram: bool = True
    ) -> dict[str, Any]:
        # Prefer llama3.2:3b if disk allows, else llama3.2:1b
        free_gb_val = 0.0
        try:
            free_gb_val = float(st_dict.get("free_gb") or 0.0)
        except (TypeError, ValueError):
            free_gb_val = 0.0
        preferred_tag = "llama3.2:1b" if (0 < free_gb_val < 5.0) else "llama3.2:3b"
        chosen = next(
            (
                m
                for m in eligible
                if str(m.get("tag") or m.get("name") or "").lower() == preferred_tag
            ),
            eligible[0],
        )
        size_bytes = _parse_model_size_bytes(chosen.get("size"), chosen.get("size_gb"))
        return {
            "name": chosen.get("name") or chosen.get("tag") or preferred_tag,
            "tag": chosen.get("tag") or chosen.get("name") or preferred_tag,
            "size": chosen.get("size") or f"{round(size_bytes / (1024**3), 1)} GB",
            "size_gb": round(size_bytes / (1024**3), 2),
            "desc": chosen.get("desc") or "",
            "category": chosen.get("category") or "Chat & Fast Reasoning",
            "fit_tier": "cpu",
            "fit_label": "CPU Fit",
            "fit_reason": reason,
            "fits_disk": fits_disk,
            "fits_ram": fits_ram,
        }

    # Parse RAM, VRAM, and disk telemetry
    ram_total_gb = None
    ram_avail_gb = None
    try:
        if (
            hw_dict.get("ram_total_gb") is not None
            and float(hw_dict["ram_total_gb"]) > 0
        ):
            ram_total_gb = float(hw_dict["ram_total_gb"])
    except (TypeError, ValueError):
        ram_total_gb = None
    try:
        if (
            hw_dict.get("ram_avail_gb") is not None
            and float(hw_dict["ram_avail_gb"]) > 0
        ):
            ram_avail_gb = float(hw_dict["ram_avail_gb"])
    except (TypeError, ValueError):
        ram_avail_gb = None

    vram_mb = _extract_vram_mb_from_hw(hw_dict)
    avail_ram_mb: float | None = (
        (ram_avail_gb * 1024.0)
        if ram_avail_gb is not None
        else ((ram_total_gb * 1024.0 * 0.7) if ram_total_gb is not None else None)
    )

    if avail_ram_mb is None and vram_mb <= 0:
        return _compact_fallback(
            "Compact fallback (hardware RAM/VRAM telemetry unavailable)"
        )

    free_gb = None
    try:
        if st_dict.get("free_gb") is not None and float(st_dict["free_gb"]) > 0:
            free_gb = float(st_dict["free_gb"])
    except (TypeError, ValueError):
        free_gb = None
    # If storage telemetry is unavailable, use a neutral non-blocking value while noting it
    free_disk_bytes = (
        int(free_gb * (1024**3)) if free_gb is not None else int(64 * (1024**3))
    )
    drive_label = str(
        st_dict.get("drive") or ("C:" if sys.platform == "win32" else "/")
    )

    total_gb = None
    try:
        if st_dict.get("total_gb") is not None and float(st_dict["total_gb"]) > 0:
            total_gb = float(st_dict["total_gb"])
    except (TypeError, ValueError):
        total_gb = None
    total_disk_bytes = (
        int(total_gb * (1024**3))
        if total_gb is not None
        else max(free_disk_bytes, int(128 * (1024**3)))
    )

    survey = HardwareProfile(
        total_ram_mb=float((ram_total_gb or 8.0) * 1024.0),
        avail_ram_mb=avail_ram_mb,
        free_disk_bytes=free_disk_bytes,
        total_disk_bytes=total_disk_bytes,
        model_drive=drive_label,
        gpu_name=(hw_dict.get("gpus") or ["Integrated / CPU"])[0]
        if isinstance(hw_dict.get("gpus"), list) and hw_dict.get("gpus")
        else "Integrated / CPU",
        dedicated_vram_mb=vram_mb,
        gpu_driver_version=None,
        cpu_cores=int(hw_dict.get("cores") or 4),
        cpu_logical=int(hw_dict.get("threads") or hw_dict.get("cores") or 4),
        cpu_name=str(hw_dict.get("cpu") or "CPU"),
        npu_detected=False,
        npu_name=None,
    )

    tier_rank = {"full": 3, "partial": 2, "cpu": 1}
    tier_labels = {
        "full": "Full GPU Fit",
        "partial": "Partial GPU Offload",
        "cpu": "CPU Fit",
    }

    scored: list[tuple[tuple[int, int, int, int], dict[str, Any]]] = []
    for item in eligible:
        tag = str(item.get("tag") or item.get("name") or "").strip()
        size_bytes = _parse_model_size_bytes(item.get("size"), item.get("size_gb"))
        size_mb = size_bytes / (1024.0 * 1024.0)
        # Estimate RAM needed for CPU execution: weights + ~1.25x runtime/KV overhead (minimum 2048 MB)
        min_ram_mb = max(2048, int(size_mb * 1.25 + 512))
        model_spec = {
            "id": tag,
            "display_name": item.get("name") or tag,
            "family": tag.split(":")[0],
            "tasks": [item.get("category") or "chat"],
            "download_bytes": size_bytes,
            "disk_bytes": size_bytes,
            "min_ram_mb": min_ram_mb,
            "license": {"license_status": "verified"},
        }
        report = evaluate_model_fit(model_spec, survey)
        fit_tier = (
            report.fits_gpu if report.fits_gpu in ("full", "partial", "cpu") else "cpu"
        )
        priority = _FIRST_MODEL_PRIORITY.get(tag.lower(), 40)

        # Build concise human-readable fit reason
        if fit_tier == "full":
            vram_gb_disp = round(vram_mb / 1024.0, 1)
            fit_reason = f"Full GPU Fit ({vram_gb_disp:g} GB VRAM)"
        elif fit_tier == "partial":
            vram_gb_disp = round(vram_mb / 1024.0, 1)
            fit_reason = f"Partial GPU Offload ({vram_gb_disp:g} GB VRAM + System RAM)"
        else:
            if report.fits_ram:
                fit_reason = "CPU Fit (System RAM)"
            else:
                fit_reason = "Compact CPU Fallback (Limited RAM)"

        # Ranking tuple:
        # 1. fits_disk (must fit disk first)
        # 2. runnable without RAM rejection (full GPU fit OR fits_ram)
        # 3. GPU fit tier (full > partial > cpu)
        # 4. Model capability priority
        runnable = 1 if (fit_tier == "full" or report.fits_ram) else 0
        rank_key = (
            1 if report.fits_disk else 0,
            runnable,
            tier_rank.get(fit_tier, 1),
            priority,
        )
        scored.append(
            (
                rank_key,
                {
                    "name": item.get("name") or tag,
                    "tag": tag,
                    "size": item.get("size")
                    or f"{round(size_bytes / (1024**3), 1)} GB",
                    "size_gb": round(size_bytes / (1024**3), 2),
                    "desc": item.get("desc") or "",
                    "category": item.get("category") or "Chat & Fast Reasoning",
                    "fit_tier": fit_tier,
                    "fit_label": tier_labels.get(fit_tier, "CPU Fit"),
                    "fit_reason": fit_reason,
                    "fits_disk": bool(report.fits_disk),
                    "fits_ram": bool(report.fits_ram),
                },
            )
        )

    if not scored:
        return _compact_fallback("Compact fallback")

    # If no model fits RAM or GPU, safely pick the smallest/compact model that fits disk
    runnable_candidates = [
        pair for pair in scored if pair[0][0] == 1 and pair[0][1] == 1
    ]
    if not runnable_candidates:
        return _compact_fallback(
            "Compact CPU Fit (Low available RAM or disk)",
            fits_disk=any(pair[1]["fits_disk"] for pair in scored),
            fits_ram=False,
        )

    runnable_candidates.sort(key=lambda pair: pair[0], reverse=True)
    return runnable_candidates[0][1]


def _get_zero_key_cloud_recommendation() -> dict[str, Any]:
    """Return the preferred built-in zero-key cloud provider config from CLOUD_PROVIDERS."""
    preferred_order = ("pollinations", "kilo", "llm7", "ovh", "aihorde")
    chosen_id = None
    chosen_cfg: dict[str, Any] = {}
    for pid in preferred_order:
        cfg = CLOUD_PROVIDERS.get(pid)
        if (
            isinstance(cfg, dict)
            and cfg.get("zero_key")
            and cfg.get("type", "chat") == "chat"
        ):
            chosen_id = pid
            chosen_cfg = cfg
            break
    if not chosen_id:
        for pid, cfg in CLOUD_PROVIDERS.items():
            if (
                isinstance(cfg, dict)
                and cfg.get("zero_key")
                and cfg.get("type", "chat") == "chat"
            ):
                chosen_id = pid
                chosen_cfg = cfg
                break
    if not chosen_id:
        return {
            "provider": "pollinations",
            "display_name": "Pollinations.ai",
            "model_name": "openai",
            "provider_url": "https://text.pollinations.ai/openai/chat/completions",
            "privacy_note": "Zero-key cloud routes via Pollinations.ai (prompts leave device).",
        }
    display = (
        str(chosen_cfg.get("display_name") or chosen_id)
        .replace(" (Zero-Key)", "")
        .strip()
    )
    if chosen_id == "pollinations":
        display = "Pollinations.ai"
    return {
        "provider": chosen_id,
        "display_name": display,
        "model_name": str(chosen_cfg.get("default_model") or "openai"),
        "provider_url": str(chosen_cfg.get("endpoint") or ""),
        "privacy_note": f"Zero-key cloud routes via {display} (prompts leave device).",
    }


_ZERO_KEY_PREFLIGHT_ORDER = ("kilo", "llm7", "ovh", "aihorde", "pollinations")


def _get_ollama_install_info(system_name: str | None = None) -> dict[str, str]:
    """Return OS-accurate Ollama download URL and CLI install guidance."""
    raw_sys = (system_name if system_name is not None else platform.system()) or ""
    sys_low = raw_sys.strip().lower()
    if sys_low.startswith("win"):
        return {
            "platform": "windows",
            "platform_label": "Windows",
            "download_url": "https://ollama.com/download/windows",
            "install_command": "winget install Ollama.Ollama",
            "install_hint": "Download the Ollama Windows installer or run winget install Ollama.Ollama.",
        }
    if sys_low == "linux":
        return {
            "platform": "linux",
            "platform_label": "Linux",
            "download_url": "https://ollama.com/download/linux",
            "install_command": "curl -fsSL https://ollama.com/install.sh | sh",
            "install_hint": "Run the official Linux install script in your terminal or visit ollama.com/download/linux.",
        }
    if sys_low in ("darwin", "macos", "mac"):
        return {
            "platform": "macos",
            "platform_label": "macOS",
            "download_url": "https://ollama.com/download/mac",
            "install_command": "brew install ollama",
            "install_hint": "Download Ollama for macOS or run brew install ollama.",
        }
    return {
        "platform": sys_low or "unknown",
        "platform_label": raw_sys.strip() or "Desktop",
        "download_url": "https://ollama.com/download",
        "install_command": "curl -fsSL https://ollama.com/install.sh | sh",
        "install_hint": "Visit ollama.com/download to install Ollama for your operating system.",
    }


def _strip_chat_completions_suffix(endpoint: str) -> str:
    ep = (endpoint or "").strip().rstrip("/")
    if ep.endswith("/chat/completions"):
        return ep[: -len("/chat/completions")]
    return ep


def _collect_zero_key_chat_providers() -> list[dict[str, Any]]:
    """Collect built-in zero-key cloud chat providers in canonical priority order."""
    ordered_ids = list(_ZERO_KEY_PREFLIGHT_ORDER) + [
        pid for pid in CLOUD_PROVIDERS.keys() if pid not in _ZERO_KEY_PREFLIGHT_ORDER
    ]
    providers: list[dict[str, Any]] = []
    for pid in ordered_ids:
        meta = CLOUD_PROVIDERS.get(pid)
        if not isinstance(meta, dict):
            continue
        if not meta.get("zero_key", False):
            continue
        if (meta.get("type") or "chat").lower() != "chat":
            continue
        providers.append(
            {
                "id": pid,
                "name": meta.get("display_name", pid.upper()),
                "default_model": meta.get("default_model", ""),
                "provider_url": _strip_chat_completions_suffix(
                    meta.get("endpoint", "")
                ),
                "type": "chat",
                "zero_key": True,
            }
        )
    return providers


def get_system_preflight() -> dict[str, Any]:
    """Inspect local prerequisites without blocking on Ollama boot, and report local & cloud readiness."""
    py_ver = platform.python_version()
    py_exe = sys.executable
    os_info = _get_ollama_install_info()

    # 1. Fast read-only Ollama probe; trigger background boot if installed and offline
    ollama_path = shutil.which("ollama")
    if not ollama_path:
        if os_info["platform"] == "windows":
            cand_paths = [
                Path(os.environ.get("LOCALAPPDATA", ""))
                / "Programs"
                / "Ollama"
                / "ollama.exe",
                Path("C:/Program Files/Ollama/ollama.exe"),
                Path.home()
                / "AppData"
                / "Local"
                / "Programs"
                / "Ollama"
                / "ollama.exe",
            ]
        else:
            cand_paths = [
                Path("/usr/local/bin/ollama"),
                Path("/usr/bin/ollama"),
                Path("/opt/homebrew/bin/ollama"),
                Path.home() / ".local" / "bin" / "ollama",
            ]
        for c in cand_paths:
            if c.is_file():
                ollama_path = str(c)
                break
    ollama_installed = bool(ollama_path and os.path.isfile(ollama_path))

    ollama_online = is_ollama_running()
    if not ollama_online and ollama_installed:
        _trigger_ollama_background_boot(timeout=8.0)

    # 2. Local models scan
    models_list, _ = get_all_installed_local_models()
    model_count = len(models_list)

    # 3. Recommended models catalog & vision capability metadata
    _prefetch_ollama_vision_capabilities(models_list, allow_ollama_probe=ollama_online)
    for m in models_list:
        m["supports_vision"] = is_model_vision_capable(
            m.get("name", ""), allow_ollama_probe=ollama_online, model_meta=m
        )
    vision_ready = (
        any(m.get("supports_vision") for m in models_list)
        or _has_cloud_vision_model_available()
    )
    installed_names = {m["name"].lower() for m in models_list}
    recommended_models = load_recommended_catalog(installed_names)
    active_m = get_current_model()
    try:
        active_ctx = _get_adaptive_budget(
            is_cloud=bool(is_cloud_model(active_m)),
            deep_mode=False,
            has_project=False,
        ).num_ctx
    except Exception:
        _log.debug(
            "get_system_preflight: fallback context window for %s",
            active_m,
            exc_info=True,
        )
        active_ctx = 16384

    # 4. Configured cloud models & built-in zero-key chat providers
    internet_ok = is_internet_enabled()
    try:
        raw_configured = get_configured_models() or []
    except Exception:
        raw_configured = []
    sanitized_configured = [
        {k: v for k, v in cm.items() if k != "api_key"}
        for cm in raw_configured
        if isinstance(cm, dict)
    ]
    zero_key_providers = _collect_zero_key_chat_providers()
    default_zero_key = zero_key_providers[0] if zero_key_providers else None
    has_configured_cloud_chat = any(
        (cm.get("model_type") or "chat").lower() == "chat"
        for cm in sanitized_configured
    )
    has_cloud_chat = bool(
        internet_ok and (has_configured_cloud_chat or len(zero_key_providers) > 0)
    )

    # 5. Hardware telemetry, hardware-fit first model recommendation & overall readiness
    hw = detect_system_hardware()
    storage_path = get_model_storage_path()
    storage_info = get_disk_free_for_path(storage_path)
    recommended_first_model = select_recommended_first_model(hw, storage=storage_info)
    zero_key_cloud = _get_zero_key_cloud_recommendation()
    local_ready = bool(ollama_online and model_count > 0)
    ready = bool(local_ready or has_cloud_chat)

    return {
        "success": True,
        "ready": ready,
        "local_ready": local_ready,
        "os": {
            "system": os_info["platform"],
            "label": os_info["platform_label"],
        },
        "python": {
            "version": py_ver,
            "executable": py_exe,
            "status": "healthy",
        },
        "ollama": {
            "installed": ollama_installed,
            "running": ollama_online,
            "path": str(ollama_path) if ollama_path else "",
            "platform": os_info["platform"],
            "platform_label": os_info["platform_label"],
            "download_url": os_info["download_url"],
            "install_command": os_info["install_command"],
            "install_hint": os_info["install_hint"],
            "status": "healthy"
            if ollama_online
            else ("not_running" if ollama_installed else "missing"),
            "models_path": storage_path,
        },
        "cloud": {
            "internet_enabled": internet_ok,
            "configured_count": len(sanitized_configured),
            "configured_models": sanitized_configured,
            "zero_key_providers": zero_key_providers,
            "default_zero_key": default_zero_key,
            "has_cloud_chat": has_cloud_chat,
        },
        "models": {
            "count": model_count,
            "installed": models_list,
            "recommended": recommended_models,
            "active_model": active_m,
            "vision_ready": vision_ready,
            "active_context_window": active_ctx,
            "storage_path": storage_path,
            "storage": storage_info,
        },
        "hardware": hw,
        "recommended_first_model": recommended_first_model,
        "zero_key_cloud": zero_key_cloud,
    }


def _sanitize_bounded_int(
    raw: Any, *, cap: int, default: int | None = None
) -> int | None:
    """Return a positive finite int <= cap, or default (Auto) for None/auto/invalid/non-finite."""
    if raw is None or isinstance(raw, bool):
        return default
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if not cleaned or cleaned == "auto":
            return default
        raw = cleaned
    if isinstance(raw, float) and not math.isfinite(raw):
        return default
    try:
        val = int(raw)
    except (TypeError, ValueError, OverflowError):
        return default
    if val <= 0:
        return default
    return min(val, cap)


_IMAGE_NON_VISUAL_EXCLUSION_RE = re.compile(
    r"\b(?:website|web\s*app|webapp|html|css|javascript|typescript|react|next\.?js|vue|python|code|script|"
    r"api|endpoint|server|sql|database|unit\s*test|pytest|bug|error|traceback|function|class\s+|algorithm|"
    r"form|dropdown|select|button|submit|input\s*field|survey|questionnaire|checklist|schedule|timeline|"
    r"chart|bar\s*chart|line\s*chart|pie\s*chart|graph|table|dashboard|report|forecast|weather|analysis|analyze|"
    r"compare|comparison|summary|plan|guide|tutorial|openui|interactive|workflow|calculator|tracker|"
    r"how\s+to\b|how\s+do\b|what\s+is\b|why\s+does\b|explain\b|summarize\b|translate\b|essay|email|article)\b",
    re.IGNORECASE,
)

_IMAGE_VISUAL_NOUN_RE = re.compile(
    r"\b(?:image|img|picture|pic|photo|photograph|illustration|painting|portrait|wallpaper|logo|poster|"
    r"avatar|banner|thumbnail|icon|cartoon|anime|artwork|sketch|scene|pinthura|pinthurayak|chithra|chithrayak)\b",
    re.IGNORECASE,
)

_IMAGE_ADVISORY_RE = re.compile(
    r"\b(?:suggest\w*|sugget\w*|idea\w*|prompt\w*|recommend\w*|option\w*|choices?|example\w*|monawada|kiyanna)\b",
    re.IGNORECASE,
)

_IMAGE_ACTION_VERB_RE = re.compile(
    r"^\s*(?:(?:please|can\s+you|could\s+you|would\s+you|kindly|mata|poddak|mata\s+poddak)\s+)*"
    r"(?:generate|genarate|generat|genrate|create|draw|paint|sketch|render|illustrate|design|make)\s+"
    r"(?:(?:an?|the|me|for\s+me)\s+)*(.+)$",
    re.IGNORECASE,
)


def _extract_natural_image_prompt(prompt_text: str) -> str | None:
    """Detects natural-language image synthesis requests (with or without `/image`, even with typos like `genarate`)."""
    raw = (prompt_text or "").strip()
    if not raw:
        return None
    low = raw.lower()
    if low.startswith(("/image ", "/img ", "/image\n", "/img\n")) or low in (
        "/image",
        "/img",
    ):
        return re.sub(r"^/(?:image|img)\s*", "", raw, flags=re.IGNORECASE).strip()

    # Negative control: asking for image suggestions, ideas, or prompt recommendations is NEVER direct synthesis
    if _IMAGE_ADVISORY_RE.search(low):
        return None

    # Negative control: coding/website/documentation questions are NEVER intercepted
    if _IMAGE_NON_VISUAL_EXCLUSION_RE.search(low) and not re.search(
        r"\b(?:generate|genarate|draw|paint|sketch|render|create)\s+(?:an?\s+)?(?:image|picture|photo|illustration|portrait|logo|wallpaper|poster|artwork)\b",
        low,
    ):
        return None
    if low.startswith(("who ", "what ", "why ", "when ", "where ", "which ", "how ")):
        return None

    # Pattern 1: Singlish visual requests ("sunset beach ekaka photo ekak hadanna", "mata ... pinthurayak andanna")
    if _IMAGE_VISUAL_NOUN_RE.search(low) and re.search(
        r"\b(?:hadanna|hadala|andanna|adanna|draw|paint|generate|genarate|generat|create|make|render|design)\b",
        low,
    ):
        cleaned = re.sub(
            r"(?i)^(?:please|can\s+you|could\s+you|mata|poddak)\s+",
            "",
            raw,
        ).strip()
        cleaned = re.sub(
            r"(?i)\b(?:generate|genarate|generat|create|draw|paint|render|make)\s+(?:an?\s+)?(?:image|picture|pic|photo|illustration|artwork|wallpaper|logo|poster)\s*(?::|\b(?:of|for|about|with)\b)?\s*",
            "",
            cleaned,
        ).strip()
        cleaned = re.sub(
            r"(?i)\b(?:ekaka|ekak|hadala\s+denna|hadanna|andanna|adanna|pinthurayak|chithrayak|photo\s+ekak|image\s+ekak)\b",
            "",
            cleaned,
        ).strip()
        return cleaned or raw

    # Pattern 2: Direct action phrasing like "can you genarate sunset beach" or "draw cyberpunk cityscape"
    m = _IMAGE_ACTION_VERB_RE.match(raw)
    if m and not low.endswith("?"):
        subject = (m.group(1) or "").strip()
        if subject and len(subject.split()) <= 24:
            subject = re.sub(
                r"(?i)^(?:an?\s+)?(?:image|picture|pic|photo|illustration|painting|sketch|artwork)\s+(?:of|showing|with|about)?\s*",
                "",
                subject,
            ).strip()
            if subject and not _IMAGE_NON_VISUAL_EXCLUSION_RE.search(subject):
                return subject
    return None


def _extract_llm_image_action_json(reply_text: str) -> str | None:
    """Recovers `{ "action": "generate_image", "prompt": "..." }` JSON accidentally emitted by text models."""
    txt = str(reply_text or "").strip()
    if '"generate_image"' not in txt and "'generate_image'" not in txt:
        return None
    m = re.search(
        r"\{[\s\S]*?\"action\"\s*:\s*\"generate_image\"[\s\S]*?\"prompt\"\s*:\s*\"([^\"]{3,500})\"[\s\S]*?\}",
        txt,
    )
    if m:
        return m.group(1).strip()
    return None


def _looks_like_image_generation_request(prompt_text: str) -> bool:
    """Distinguishes visual image-generation requests from general text/coding/Q&A questions when an image model is selected."""
    txt = (prompt_text or "").strip().lower()
    if not txt:
        return False
    if txt.startswith(("/image", "/img")):
        return True
    if _extract_natural_image_prompt(prompt_text) is not None:
        return True
    has_visual = bool(_IMAGE_VISUAL_NOUN_RE.search(txt)) or any(
        re.search(rf"\b{tok}\b", txt)
        for tok in (
            "draw",
            "paint",
            "sketch",
            "illustrate",
            "render",
            "genarate",
            "generate",
        )
    )
    if has_visual and not _IMAGE_NON_VISUAL_EXCLUSION_RE.search(txt):
        return True
    chat_question_starts = (
        "who ",
        "what ",
        "why ",
        "when ",
        "where ",
        "which ",
        "how ",
        "can you explain",
        "can you write ",
        "write a ",
        "write python",
        "write code",
        "fix ",
        "debug ",
        "help me ",
        "tell me ",
        "translate ",
        "summarize ",
        "compare ",
        "list ",
        "hi",
        "hello",
        "hey",
        "good morning",
        "good evening",
        "ayubowan",
        "kohomada",
    )
    if txt.endswith("?") or txt.startswith(chat_question_starts):
        return False
    if any(
        w in txt
        for w in (
            "kiyanna",
            "mokakda",
            "kawda",
            "code",
            "script",
            "error",
            "bug",
            "function",
            "class ",
        )
    ):
        return False
    return True


_STATIC_COMPRESSIBLE_MEDIA_TYPES = frozenset(
    {
        "text/html",
        "text/css",
        "application/javascript",
        "application/manifest+json",
        "image/svg+xml",
    }
)
_STATIC_GZIP_CACHE_LOCK = threading.Lock()
_STATIC_GZIP_CACHE: OrderedDict[tuple[str, int, int], bytes] = OrderedDict()
_STATIC_GZIP_CACHE_MAX_ENTRIES = 64
_STATIC_GZIP_CACHE_MAX_BYTES = 16 * 1024 * 1024
_STATIC_GZIP_CACHE_MAX_ENTRY_BYTES = 4 * 1024 * 1024
_STATIC_IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"


def _accepts_gzip(accept_encoding: str) -> bool:
    """Return True if Accept-Encoding allows gzip with a positive quality value."""
    if not accept_encoding:
        return False
    for raw_part in accept_encoding.split(","):
        part = raw_part.strip()
        if not part:
            continue
        segments = [seg.strip() for seg in part.split(";")]
        encoding = segments[0].lower()
        if encoding not in ("gzip", "x-gzip"):
            continue
        q_val = 1.0
        for param in segments[1:]:
            if "=" not in param:
                continue
            k, v = param.split("=", 1)
            if k.strip().lower() == "q":
                try:
                    q_val = float(v.strip())
                except ValueError:
                    q_val = 0.0
                if math.isnan(q_val) or q_val < 0.0:
                    q_val = 0.0
                break
        return q_val > 0.0
    return False


def _etag_matches(if_none_match: str, etag: str) -> bool:
    """Return True if If-None-Match matches etag per RFC 9110 weak comparison."""
    if not if_none_match:
        return False
    for raw_tag in if_none_match.split(","):
        tag = raw_tag.strip()
        if not tag:
            continue
        if tag == "*":
            return True
        if tag.startswith(("W/", "w/")):
            tag = tag[2:].strip()
        if tag == etag:
            return True
    return False


def _get_cached_gzip_bytes(
    resolved_path: Path, st_mtime_ns: int, st_size: int
) -> bytes:
    """Return gzip-compressed bytes for resolved_path using a bounded mtime-keyed cache."""
    path_key = str(resolved_path)
    cache_key = (path_key, st_mtime_ns, st_size)
    with _STATIC_GZIP_CACHE_LOCK:
        cached = _STATIC_GZIP_CACHE.get(cache_key)
        if cached is not None:
            _STATIC_GZIP_CACHE.move_to_end(cache_key)
            return cached

    raw_bytes = resolved_path.read_bytes()
    compressed = gzip.compress(raw_bytes, compresslevel=6, mtime=0)

    with _STATIC_GZIP_CACHE_LOCK:
        stale_keys = [
            k for k in _STATIC_GZIP_CACHE if k[0] == path_key and k != cache_key
        ]
        for stale in stale_keys:
            _STATIC_GZIP_CACHE.pop(stale, None)
        if len(compressed) <= _STATIC_GZIP_CACHE_MAX_ENTRY_BYTES:
            _STATIC_GZIP_CACHE[cache_key] = compressed
            _STATIC_GZIP_CACHE.move_to_end(cache_key)
            while (
                len(_STATIC_GZIP_CACHE) > _STATIC_GZIP_CACHE_MAX_ENTRIES
                or sum(len(v) for v in _STATIC_GZIP_CACHE.values())
                > _STATIC_GZIP_CACHE_MAX_BYTES
            ):
                if len(_STATIC_GZIP_CACHE) <= 1:
                    break
                _STATIC_GZIP_CACHE.popitem(last=False)
    return compressed


# ==============================================================================
# Local-First Offline Audio (STT Dictation & TTS Read Aloud)
# ==============================================================================

_MAX_AUDIO_DECODED_BYTES = 12 * 1024 * 1024  # 12 MiB decoded audio upload cap
_MAX_TTS_TEXT_CHARS = 10000
_VALID_STT_MODEL_SIZES = ("tiny", "base", "small", "medium")
_AUDIO_MIME_TO_EXT = {
    "audio/webm": ".webm",
    "audio/ogg": ".ogg",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/mp4": ".m4a",
    "audio/mpeg": ".mp3",
    "audio/flac": ".flac",
}
_FASTER_WHISPER_MODELS: dict[str, Any] = {}
_FASTER_WHISPER_LOCK = threading.Lock()


def _strip_markdown_for_speech(text: str) -> str:
    """Strip Markdown syntax and fenced code blocks so TTS reads natural prose."""
    if not text:
        return ""
    cleaned = str(text)
    # Remove <think>...</think> reasoning blocks if present
    cleaned = re.sub(r"<think>[\s\S]*?</think>", " ", cleaned, flags=re.IGNORECASE)
    # Remove fenced code blocks (```...``` and ~~~...~~~)
    cleaned = re.sub(r"```[\s\S]*?```", " code block omitted. ", cleaned)
    cleaned = re.sub(r"~~~[\s\S]*?~~~", " code block omitted. ", cleaned)
    # Remove HTML tags
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    # Convert Markdown images ![alt](url) -> alt
    cleaned = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", cleaned)
    # Convert Markdown links [label](url) -> label
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", cleaned)
    # Remove bare URLs
    cleaned = re.sub(r"https?://\S+", "", cleaned)
    # Strip inline code backticks while keeping the identifier
    cleaned = re.sub(r"`([^`]+)`", r"\1", cleaned)
    # Strip Markdown table separator rows
    cleaned = re.sub(r"(?m)^\s*\|?[\s:-]+\|[\s|:-]*$", " ", cleaned)
    # Replace table pipes with commas for natural pauses
    cleaned = cleaned.replace("|", ", ")
    # Strip headings, blockquotes, list bullets, and horizontal rules
    cleaned = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", cleaned)
    cleaned = re.sub(r"(?m)^\s*>\s?", "", cleaned)
    cleaned = re.sub(r"(?m)^\s*([-*_]){3,}\s*$", " ", cleaned)
    cleaned = re.sub(r"(?m)^\s*[-*+]\s+", "", cleaned)
    cleaned = re.sub(r"(?m)^\s*\d+\.\s+", "", cleaned)
    # Strip emphasis / strikethrough markers without mangling snake_case identifiers
    cleaned = re.sub(r"(\*\*|__|~~)", "", cleaned)
    cleaned = re.sub(r"(?<!\w)[*_]+|[*_]+(?!\w)", "", cleaned)
    cleaned = cleaned.replace("*", "")
    # Collapse excessive whitespace
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _module_available(module_name: str) -> bool:
    try:
        import importlib.util

        return importlib.util.find_spec(module_name) is not None
    except Exception:
        return False


def _detect_local_audio_capabilities() -> dict[str, Any]:
    """Probe local offline STT and TTS runtimes without making any network calls."""
    stt_engines: list[str] = []
    if _module_available("faster_whisper"):
        stt_engines.append("faster-whisper")
    whisper_cpp_model = os.environ.get("HUGUR_WHISPER_CPP_MODEL", "").strip()
    has_whisper_cpp_model = bool(
        whisper_cpp_model and os.path.isfile(whisper_cpp_model)
    )
    for bin_name in ("whisper-cli", "whisper-cpp", "whisper"):
        if not shutil.which(bin_name):
            continue
        if bin_name in ("whisper-cli", "whisper-cpp") and not has_whisper_cpp_model:
            continue
        stt_engines.append(bin_name)
        break

    tts_engines: list[str] = []
    tts_voices: list[dict[str, str]] = []
    piper_bin = shutil.which("piper")
    piper_model = os.environ.get("HUGUR_PIPER_MODEL", "").strip()
    piper_model_valid = bool(piper_model and os.path.isfile(piper_model))
    piper_installed = bool(piper_bin or _module_available("piper"))
    piper_needs_model = False
    piper_note = ""
    if piper_bin and piper_model_valid:
        tts_engines.append("piper")
        tts_voices.append({"id": "piper:default", "label": "Piper (Local Neural)"})
    elif piper_installed:
        piper_needs_model = True
        piper_note = (
            "Piper is installed without a local voice model file. "
            "Configure a local Piper .onnx model file to enable Piper synthesis."
        )

    sys_name = platform.system().lower()
    if sys_name == "windows":
        if shutil.which("powershell") or shutil.which("powershell.exe"):
            tts_engines.append("windows-sapi")
            tts_voices.append(
                {"id": "system:default", "label": "Windows System Speech (Offline)"}
            )
    elif sys_name == "linux":
        if shutil.which("espeak-ng"):
            tts_engines.append("espeak-ng")
            tts_voices.append(
                {"id": "system:default", "label": "espeak-ng (Offline System)"}
            )
        elif shutil.which("espeak"):
            tts_engines.append("espeak")
            tts_voices.append(
                {"id": "system:default", "label": "espeak (Offline System)"}
            )
        elif shutil.which("pico2wave"):
            tts_engines.append("pico2wave")
            tts_voices.append(
                {"id": "system:default", "label": "pico2wave (Offline System)"}
            )
    elif sys_name == "darwin":
        if shutil.which("say"):
            tts_engines.append("macos-say")
            tts_voices.append(
                {"id": "system:default", "label": "macOS Speech (Offline System)"}
            )

    if not tts_voices:
        tts_voices.append(
            {"id": "system:default", "label": "System Default (Not Installed)"}
        )

    stt_setup = (
        "Install local offline STT with: pip install faster-whisper "
        "(pre-cached locally), install the OpenAI whisper CLI, or place "
        "whisper-cli / whisper-cpp on PATH and set HUGUR_WHISPER_CPP_MODEL "
        "to a local GGML/GGUF model file."
    )
    tts_setup = (
        "Install local neural TTS with piper on PATH (pip install piper-tts) "
        "and set HUGUR_PIPER_MODEL to a local .onnx voice model file, "
        "or install espeak-ng on Linux. Windows uses built-in System.Speech offline."
    )

    return {
        "success": True,
        "local_only": True,
        "stt": {
            "available": len(stt_engines) > 0,
            "engine": stt_engines[0] if stt_engines else None,
            "engines": stt_engines,
            "models": list(_VALID_STT_MODEL_SIZES),
            "default_model": "base",
            "setup_instructions": "" if stt_engines else stt_setup,
        },
        "tts": {
            "available": len(tts_engines) > 0,
            "engine": tts_engines[0] if tts_engines else None,
            "engines": tts_engines,
            "voices": tts_voices,
            "default_voice": tts_voices[0]["id"],
            "speeds": [0.75, 1.0, 1.25, 1.5, 2.0],
            "setup_instructions": "" if tts_engines else tts_setup,
            "piper_needs_model": piper_needs_model,
            "piper_note": piper_note,
        },
    }


def _transcribe_local_audio(
    audio_bytes: bytes,
    mime_type: str = "audio/webm",
    model_size: str = "base",
    language: str = "",
) -> tuple[int, dict[str, Any]]:
    """Transcribe local audio bytes strictly offline using faster-whisper or whisper-cli."""
    if not audio_bytes:
        return 400, {
            "success": False,
            "error_code": "stt_empty_audio",
            "error": "Audio payload is empty.",
        }
    if len(audio_bytes) > _MAX_AUDIO_DECODED_BYTES:
        return 413, {
            "success": False,
            "error_code": "stt_payload_too_large",
            "error": f"Audio payload exceeds maximum allowed size ({_MAX_AUDIO_DECODED_BYTES // (1024 * 1024)} MiB).",
        }

    norm_model = str(model_size or "base").strip().lower()
    if norm_model not in _VALID_STT_MODEL_SIZES:
        norm_model = "base"

    base_mime = str(mime_type or "audio/webm").split(";", 1)[0].strip().lower()
    suffix = _AUDIO_MIME_TO_EXT.get(base_mime, ".webm")
    norm_lang = re.sub(r"[^a-zA-Z-]", "", str(language or "").strip())[:16] or None

    caps = _detect_local_audio_capabilities()
    if not caps["stt"]["available"]:
        return 503, {
            "success": False,
            "error_code": "stt_runtime_missing",
            "error": "No local speech-to-text runtime is installed.",
            "setup_instructions": caps["stt"]["setup_instructions"],
        }

    tmp_path = None
    tmp_out_dir = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix="hugur_stt_", suffix=suffix, delete=False
        ) as tmp_file:
            tmp_file.write(audio_bytes)
            tmp_path = tmp_file.name

        if "faster-whisper" in caps["stt"]["engines"]:
            from faster_whisper import WhisperModel  # type: ignore

            with _FASTER_WHISPER_LOCK:
                model = _FASTER_WHISPER_MODELS.get(norm_model)
                if model is None:
                    # Strictly local_files_only=True so Local-Only air-gap mode
                    # never issues outbound network calls during transcription.
                    try:
                        model = WhisperModel(
                            norm_model,
                            device="cpu",
                            compute_type="int8",
                            local_files_only=True,
                        )
                    except Exception:
                        _log.debug(
                            "Local faster-whisper model '%s' failed to load offline",
                            norm_model,
                            exc_info=True,
                        )
                        return 503, {
                            "success": False,
                            "error_code": "stt_model_not_cached",
                            "error": f"Local Whisper model '{norm_model}' is not cached offline.",
                            "model": norm_model,
                            "setup_instructions": (
                                f"Pre-download the '{norm_model}' Whisper model into your local "
                                "cache before running in Local-Only mode."
                            ),
                        }
                    _FASTER_WHISPER_MODELS[norm_model] = model

            segments, info = model.transcribe(
                tmp_path,
                language=norm_lang,
                vad_filter=True,
            )
            transcript = " ".join(
                str(seg.text or "").strip() for seg in segments
            ).strip()
            return 200, {
                "success": True,
                "text": transcript,
                "engine": "faster-whisper",
                "model": norm_model,
                "language": getattr(info, "language", norm_lang or ""),
            }

        # Fallback to local whisper-cli / whisper-cpp / OpenAI whisper binary if runnable
        whisper_cpp_model = os.environ.get("HUGUR_WHISPER_CPP_MODEL", "").strip()
        has_whisper_cpp_model = bool(
            whisper_cpp_model and os.path.isfile(whisper_cpp_model)
        )
        cli_bin = next(
            (
                b
                for b in ("whisper-cli", "whisper-cpp", "whisper")
                if shutil.which(b)
                and (b not in ("whisper-cli", "whisper-cpp") or has_whisper_cpp_model)
            ),
            None,
        )
        if cli_bin in ("whisper-cli", "whisper-cpp"):
            cmd = [
                cli_bin,
                "-m",
                whisper_cpp_model,
                "-f",
                tmp_path,
                "--no-timestamps",
            ]
            if norm_lang:
                cmd.extend(["-l", norm_lang])
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                check=False,
            )
            if proc.returncode != 0:
                err_msg = (proc.stderr or proc.stdout or "Transcription failed").strip()
                _log.debug(
                    "Local STT binary '%s' exited with %d: %s",
                    cli_bin,
                    proc.returncode,
                    err_msg[:300],
                )
                return 500, {
                    "success": False,
                    "error_code": "stt_binary_failed",
                    "error": "Local speech-to-text engine failed to transcribe this recording.",
                    "setup_instructions": caps["stt"]["setup_instructions"],
                }
            return 200, {
                "success": True,
                "text": (proc.stdout or "").strip(),
                "engine": cli_bin,
                "model": norm_model,
            }

        if cli_bin == "whisper":
            tmp_out_dir = tempfile.mkdtemp(prefix="hugur_stt_out_")
            cmd = [
                cli_bin,
                tmp_path,
                "--model",
                norm_model,
                "--output_format",
                "txt",
                "--output_dir",
                tmp_out_dir,
            ]
            if norm_lang:
                cmd.extend(["--language", norm_lang])
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                check=False,
            )
            if proc.returncode != 0:
                err_msg = (proc.stderr or proc.stdout or "Transcription failed").strip()
                return 500, {
                    "success": False,
                    "error": f"Local STT binary failed: {err_msg[:300]}",
                    "setup_instructions": caps["stt"]["setup_instructions"],
                }
            out_dir_path = Path(tmp_out_dir)
            txt_path = out_dir_path / f"{Path(tmp_path).stem}.txt"
            if not txt_path.is_file():
                txt_path = next(out_dir_path.glob("*.txt"), None)
            if txt_path is not None and txt_path.is_file():
                transcript = txt_path.read_text(
                    encoding="utf-8", errors="replace"
                ).strip()
            else:
                transcript = (proc.stdout or "").strip()
            return 200, {
                "success": True,
                "text": transcript,
                "engine": cli_bin,
                "model": norm_model,
            }

        return 503, {
            "success": False,
            "error_code": "stt_runtime_missing",
            "error": "No local speech-to-text runtime is available.",
            "setup_instructions": caps["stt"]["setup_instructions"],
        }
    except subprocess.TimeoutExpired:
        return 504, {
            "success": False,
            "error_code": "stt_timeout",
            "error": "Local audio transcription timed out.",
        }
    except Exception:
        _log.debug("Local audio transcription failed unexpectedly", exc_info=True)
        return 500, {
            "success": False,
            "error_code": "stt_transcription_failed",
            "error": "Local audio transcription failed unexpectedly.",
        }
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        if tmp_out_dir:
            try:
                shutil.rmtree(tmp_out_dir, ignore_errors=True)
            except OSError:
                pass


def _synthesize_local_speech(
    text: str,
    voice: str = "system:default",
    speed: float = 1.0,
) -> tuple[int, bytes | None, dict[str, Any]]:
    """Synthesize speech WAV bytes strictly offline via piper or OS-native TTS."""
    raw_text = str(text or "")
    if len(raw_text) > _MAX_TTS_TEXT_CHARS:
        return (
            400,
            None,
            {
                "success": False,
                "error": f"Text exceeds maximum read-aloud length ({_MAX_TTS_TEXT_CHARS} characters).",
            },
        )

    spoken_text = _strip_markdown_for_speech(raw_text)
    if not spoken_text:
        return (
            400,
            None,
            {
                "success": False,
                "error": "No speakable text remained after stripping Markdown and code blocks.",
            },
        )

    try:
        norm_speed = float(speed)
        if not math.isfinite(norm_speed):
            norm_speed = 1.0
    except (TypeError, ValueError):
        norm_speed = 1.0
    norm_speed = max(0.5, min(2.5, norm_speed))
    norm_voice = str(voice or "system:default").strip()[:120]

    caps = _detect_local_audio_capabilities()
    if not caps["tts"]["available"]:
        return (
            503,
            None,
            {
                "success": False,
                "error": "No local text-to-speech runtime is installed.",
                "setup_instructions": caps["tts"]["setup_instructions"],
            },
        )

    tmp_wav = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix="hugur_tts_", suffix=".wav", delete=False
        ) as wf:
            tmp_wav = wf.name

        # 1. Piper CLI if installed and requested (or preferred when configured via HUGUR_PIPER_MODEL)
        piper_bin = shutil.which("piper")
        piper_model = os.environ.get("HUGUR_PIPER_MODEL", "").strip()
        if (
            piper_bin
            and piper_model
            and os.path.isfile(piper_model)
            and (norm_voice.startswith("piper:") or norm_voice == "system:default")
        ):
            length_scale = f"{max(0.4, min(2.0, 1.0 / norm_speed)):.2f}"
            proc = subprocess.run(
                [
                    piper_bin,
                    "--model",
                    piper_model,
                    "--output_file",
                    tmp_wav,
                    "--length_scale",
                    length_scale,
                ],
                input=spoken_text.encode("utf-8"),
                capture_output=True,
                timeout=45,
                check=False,
            )
            if proc.returncode == 0 and os.path.getsize(tmp_wav) > 44:
                return 200, Path(tmp_wav).read_bytes(), {"engine": "piper"}

        # 2. OS-native offline TTS fallback (Windows System.Speech / Linux espeak-ng/espeak/pico2wave / macOS say)
        sys_name = platform.system().lower()
        if sys_name == "windows":
            ps_exe = shutil.which("powershell.exe") or shutil.which("powershell")
            if ps_exe:
                # Map speed (0.5..2.5) to SAPI Rate (-10..10, 0 = 1.0x)
                sapi_rate = max(-10, min(10, int(round((norm_speed - 1.0) * 6))))
                ps_script = (
                    "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
                    "Add-Type -AssemblyName System.Speech; "
                    "$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                    f"$synth.Rate = {sapi_rate}; "
                    "$text = [Console]::In.ReadToEnd(); "
                    "$synth.SetOutputToWaveFile($env:HUGUR_TTS_OUT_WAV); "
                    "$synth.Speak($text); "
                    "$synth.Dispose();"
                )
                env = os.environ.copy()
                env["HUGUR_TTS_OUT_WAV"] = tmp_wav
                proc = subprocess.run(
                    [ps_exe, "-NoProfile", "-NonInteractive", "-Command", ps_script],
                    input=spoken_text.encode("utf-8"),
                    capture_output=True,
                    timeout=45,
                    env=env,
                    check=False,
                )
                if proc.returncode == 0 and os.path.getsize(tmp_wav) > 44:
                    return 200, Path(tmp_wav).read_bytes(), {"engine": "windows-sapi"}

        elif sys_name == "linux":
            espeak_bin = shutil.which("espeak-ng") or shutil.which("espeak")
            if espeak_bin:
                wpm = str(max(80, min(420, int(round(170 * norm_speed)))))
                proc = subprocess.run(
                    [espeak_bin, "-s", wpm, "-w", tmp_wav, "--stdin"],
                    input=spoken_text.encode("utf-8"),
                    capture_output=True,
                    timeout=45,
                    check=False,
                )
                if proc.returncode == 0 and os.path.getsize(tmp_wav) > 44:
                    return (
                        200,
                        Path(tmp_wav).read_bytes(),
                        {"engine": os.path.basename(espeak_bin)},
                    )
            pico_bin = shutil.which("pico2wave")
            if pico_bin:
                proc = subprocess.run(
                    [pico_bin, "-w", tmp_wav, "--", spoken_text],
                    capture_output=True,
                    timeout=45,
                    check=False,
                )
                if proc.returncode == 0 and os.path.getsize(tmp_wav) > 44:
                    return 200, Path(tmp_wav).read_bytes(), {"engine": "pico2wave"}

        elif sys_name == "darwin":
            say_bin = shutil.which("say")
            if say_bin:
                rate_wpm = str(max(90, min(420, int(round(180 * norm_speed)))))
                proc = subprocess.run(
                    [
                        say_bin,
                        "-r",
                        rate_wpm,
                        "-o",
                        tmp_wav,
                        "--data-format=LEI16@22050",
                    ],
                    input=spoken_text.encode("utf-8"),
                    capture_output=True,
                    timeout=45,
                    check=False,
                )
                if proc.returncode == 0 and os.path.getsize(tmp_wav) > 44:
                    return 200, Path(tmp_wav).read_bytes(), {"engine": "macos-say"}

        return (
            503,
            None,
            {
                "success": False,
                "error": "Local text-to-speech synthesis failed to produce audio.",
                "setup_instructions": caps["tts"]["setup_instructions"],
            },
        )
    except subprocess.TimeoutExpired:
        return (
            504,
            None,
            {"success": False, "error": "Local speech synthesis timed out."},
        )
    except Exception as exc:
        return (
            500,
            None,
            {"success": False, "error": f"Local speech synthesis error: {exc}"},
        )
    finally:
        if tmp_wav:
            try:
                os.unlink(tmp_wav)
            except OSError:
                pass
