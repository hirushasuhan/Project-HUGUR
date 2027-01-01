# ruff: noqa: E402
"""Cloud chat fallback, LLM title generation, MCP/HITL/office helpers, and static preview server."""

from __future__ import annotations

import copy
import hmac
import json
import os
import secrets
import sys
import threading
import time
import urllib.parse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .events import _bridge_event_bus, _runtime_lifecycle_mgr
from .lazy import (
    _LOCAL_VISION_HINTS,
    _MAX_RESOLVED_HITL_ACTIONS,
    BudgetPolicy,
    _connected_folders_mgr,
    _is_valid_host,
    _is_valid_origin,
    _pending_hitl_actions,
    _pending_hitl_lock,
    _resolved_hitl_actions,
    get_active_cloud_model,
    has_usable_cloud_keys,
    ingest,
    is_cloud_model,
    is_internet_enabled,
    query_cloud_ai,
    resolve_local_virtual_model,
    terminal_executor,
    workspace_guard,
)
from .local_inference import _execute_local_ollama_query
from .logging_store import _log
from .models_config import load_projects_data
from .models_ollama import (
    get_all_installed_local_models,
)
from .prompts import load_mcp_servers
from .release_helpers import _apu_find_trust_root
from .singletons import (
    _STATIC_PREVIEW_LOCK,
    _STATIC_PREVIEW_SERVERS,
    _TEAM_RUNS,
    _TEAM_RUNS_LOCK,
    _backlog_ticket_board,
    _mcp_hub,
    _mcp_vault,
    _office_control,
)
from .state import runtime_state
from .title_utils import (
    _TITLE_GENERATION_TIMEOUT_S,
    _TITLE_MAX_LEN,
    _build_heuristic_chat_title,
    _build_title_generation_prompt,
    _sanitize_generated_title,
)


def _default_update_verification(pai_dir: Path | None = None) -> dict[str, Any]:
    trust_root: Path | None = None
    try:
        base_dir = pai_dir or Path(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
        trust_root = _apu_find_trust_root(base_dir)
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
            ok_l, reply_l = _execute_local_ollama_query(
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
        ok_l, res_l = _execute_local_ollama_query(
            plan_model, prompt_txt, temperature=0.1, num_ctx=4096
        )
        return res_l if ok_l else ""

    if vision_model:

        def _local_vision(prompt_txt: str, b64_png: str) -> str:
            ok_v, res_v = _execute_local_ollama_query(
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
            srv_addr = self.server.server_address
            bound_port = int(srv_addr[1]) if isinstance(srv_addr, tuple) else 0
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
                if cand is None or workspace_guard.has_symlink_component(
                    cand, root=root
                ):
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
            from multi_agent import TeamRoleModelRegistry, assess_team_execution_policy  # type: ignore[no-redef]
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
