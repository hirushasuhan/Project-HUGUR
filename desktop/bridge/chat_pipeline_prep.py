# ruff: noqa: E402
"""Stage 1 of the chat pipeline: request normalization, presets, attachments, and fast paths."""

from __future__ import annotations

import io
import os
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .lazy import (
    _VAULT_IMAGE_EXTENSIONS,
    FREE_CLOUD_IMAGE_CATALOG,
    LOCAL_IMAGE_MODEL_CATALOG,
    DesktopController,
    DesktopOrchestrator,
    SemanticTopicRouter,
    _desktop_abort_event,
    _local_rag_store,
    append_log,
    execute_automation_task,
    find_sd_cpp_binary,
    generate_image_cloud,
    get_attachment_vault,
    get_provider_key,
    github_tools,
    is_internet_enabled,
    load_cloud_config,
    parse_automation_intent,
    parse_telegram_intent,
    parse_whatsapp_intent,
    pc_diagnostics,
    resolve_agent_mentions,
    resolve_conversational_coreference,
    resolve_ecc_slash_command,
    resolve_skill_slash_command,
    terminal_executor,
)
from .logging_store import _log
from .models_service import (
    SKILLS_CATALOG,
    _get_active_sidecar_manager,
    ensure_ollama_server,
    get_all_installed_local_models,
    get_current_model,
    get_installed_image_models,
    get_project_codebase_context,
    is_ollama_running,
)
from .presets import (
    _assistant_preset_store,
    _plugin_mgr,
    _skill_learner,
    _sync_chat_abort_event,
)
from .prompts import load_mcp_servers
from .state import runtime_state
from .system_service import (
    _build_desktop_model_callbacks,
    _extract_natural_image_prompt,
    _looks_like_image_generation_request,
    _store_pending_hitl,
    get_system_hardware_info,
)

_BUILTIN_SLASH_PREFIXES = frozenset(
    {
        "/auto",
        "/telegram",
        "/tg",
        "/desktop",
        "/mouse",
        "/ui",
        "/mail",
        "/whatsapp",
        "/wa",
        "/youtube",
        "/yt",
        "/open",
        "/weather",
        "/image",
        "/img",
        "/deep",
        "/tot",
        "/swarm",
        "/council",
        "/team",
        "/wifi",
        "/doctor",
        "/disk",
        "/network",
        "/battery",
        "/processes",
        "/ps",
        "/cmd",
        "/github",
        "/branch",
        "/push",
        "/pull",
        "/ci",
        "/pr",
        "/deps",
        "/release-radar",
        "/scope",
        "/archaeology",
        "/time",
        "/help",
        "/clear",
        "/web",
        "/search",
        "/mcp",
        "/models",
        "/projects",
        "/settings",
        "/internet",
        "/factcheck",
        "/supervisor",
        "/antigravity",
    }
)


def run_pc_diagnostic_action(intent: dict[str, Any]) -> dict[str, Any]:
    """Execute a read-only local PC diagnostic action."""
    kind = str(intent.get("kind") or "wifi").lower()
    if kind == "wifi":
        return pc_diagnostics.get_wifi_full_report()
    if kind == "disk":
        return pc_diagnostics.get_disk_storage_report()
    if kind == "battery":
        return pc_diagnostics.get_battery_power_report()
    if kind == "network":
        return pc_diagnostics.get_network_interfaces_report()
    if kind == "processes":
        return pc_diagnostics.get_top_processes_report()
    if kind == "time":
        return pc_diagnostics.format_clock_report()
    if kind == "doctor":
        hw = get_system_hardware_info()
        installed, _ = get_all_installed_local_models()
        return pc_diagnostics.get_system_doctor_report(
            hardware_info=hw,
            ollama_running=is_ollama_running(),
            installed_model_count=len(installed),
        )
    if kind == "cmd":
        cmd_str = str(intent.get("command") or "")
        res = pc_diagnostics.run_safe_readonly_cmd(cmd_str)
        if not res.get("success") and res.get("error"):
            return {
                "success": False,
                "kind": "cmd",
                "title": "Command Policy Guard",
                "markdown": f"### Read-Only Command Guard\n\n{res['error']}",
                **res,
            }
        return res
    return {"success": False, "error": f"Unknown diagnostic kind: {kind}"}


def compact_and_align_conversation_history(
    history: list[dict[str, Any]], current_prompt: str
) -> tuple[str, str]:
    """Topic-isolated conversational alignment, coreference resolution, and history compaction."""
    if not history or not isinstance(history, list):
        return current_prompt, current_prompt

    if os.environ.get("HUGUR_TOPIC_ISOLATION", "1").strip() != "0":
        try:
            routing_dec, _dag = SemanticTopicRouter().route(
                current_prompt, legacy_history=history
            )
            if routing_dec.decision == "isolated_side_branch":
                return current_prompt, current_prompt
            if routing_dec.decision == "soft_boundary":
                anchored = (
                    f"{routing_dec.soft_anchor_text}\n\nCurrent User Request:\n{current_prompt}"
                    if routing_dec.soft_anchor_text
                    else current_prompt
                )
                return routing_dec.aligned_search_query or current_prompt, anchored
            history = routing_dec.isolated_history or []
            if not history:
                return (
                    routing_dec.aligned_search_query or current_prompt,
                    current_prompt,
                )
        except Exception:
            _log.debug(
                "compact_and_align_conversation_history: topic routing suppressed exception",
                exc_info=True,
            )

    valid_msgs: list[dict[str, str]] = []
    for item in history:
        if isinstance(item, dict):
            role = item.get("role") or ("user" if item.get("is_user") else "assistant")
            content = (item.get("content") or item.get("text") or "").strip()
            if content and role in ("user", "assistant"):
                valid_msgs.append({"role": role, "content": content})

    if not valid_msgs:
        return current_prompt, current_prompt

    coref = resolve_conversational_coreference(valid_msgs, current_prompt)
    aligned_search_query = (
        coref.resolved_search_query if coref.needs_resolution else current_prompt
    )

    if not coref.needs_resolution:
        user_queries = [m["content"] for m in valid_msgs if m["role"] == "user"]
        last_user_query = user_queries[-1] if user_queries else ""
        q_low = current_prompt.lower().strip()
        standalone_q = bool(
            re.match(
                r"^(who\s+(is|are|was|were)|what\s+(model|is|are|was|were)|which\s+(model|one)|where\s+|when\s+|define\s+|hi\b|hello\b|hey\b)",
                q_low,
            )
        )
        follow_up_triggers = (
            "rate eka",
            "eeka",
            "eka gana",
            "meeka",
            "that one",
            "again",
            "how much",
            "tell me more",
            "poddak kiyanna",
            "what about",
            "and this",
            "continue",
            "thawa kiyanna",
            "explain further",
        )
        is_follow_up = (
            (not standalone_q)
            and len(current_prompt.split()) <= 6
            and any(trig in q_low for trig in follow_up_triggers)
        )
        if is_follow_up and last_user_query:
            aligned_search_query = f"{last_user_query} {current_prompt}".strip()

    if len(valid_msgs) <= 6:
        formatted = [
            f"{'User' if m['role'] == 'user' else 'Assistant'}: {m['content']}"
            for m in valid_msgs
        ]
        history_text = "\n\n".join(formatted)
        contextual_prompt = (
            "[CONVERSATION DIALOGUE CONTEXT]\n"
            "You are conversing with the user. Maintain strict relevance and continuity with this ongoing dialogue:\n\n"
            f"{history_text}\n\n"
            f"Current User Request:\n{current_prompt}"
        )
    else:
        older_turns = valid_msgs[:-6]
        recent_turns = valid_msgs[-6:]
        bullets = [
            f"- {'User asked' if m['role'] == 'user' else 'Assistant replied'}: "
            f'"{m["content"][:220].replace(chr(10), " ").strip()}"'
            for m in older_turns
        ]
        compact_summary = "\n".join(bullets[-12:])
        recent_text = "\n\n".join(
            f"{'User' if m['role'] == 'user' else 'Assistant'}: {m['content']}"
            for m in recent_turns
        )
        contextual_prompt = (
            "[CONVERSATION CONTEXT & RELEVANCE MEMORY]\n"
            "You are engaged in an ongoing multi-turn dialogue with the user. Continue directly and accurately without losing context.\n\n"
            f"--- Prior Conversation Context ---\n{compact_summary}\n\n"
            f"--- Immediate Recent Turn ---\n{recent_text}\n\n"
            f"--- Current User Request ---\nUser: {current_prompt}\nAssistant:"
        )

    return aligned_search_query, contextual_prompt


def check_image_generation_availability() -> tuple[bool, str | None, str | None]:
    """Check if any image generator (local sd.cpp, cloud paid/free FLUX, or Gemini/DALL-E) is available."""
    local_sd_imgs = _get_active_sidecar_manager().list_installed_local_image_models()
    if local_sd_imgs and find_sd_cpp_binary() is not None:
        return True, local_sd_imgs[0].get("tag", "flux-1-schnell-q4"), "local_sdcpp"

    installed_imgs = get_installed_image_models()
    if installed_imgs:
        return True, installed_imgs[0].get("tag", "sd-turbo"), "local"

    if is_internet_enabled():
        cfg = load_cloud_config()
        for cm in cfg.get("configured_models", []):
            if cm.get("model_type") == "image" and cm.get("api_key"):
                return True, cm.get("model_name"), cm.get("provider", "custom")
            if any(
                tok in cm.get("model_name", "").lower()
                for tok in ("imagen", "dall-e", "flux")
            ) and cm.get("api_key"):
                return True, cm.get("model_name"), cm.get("provider", "custom")

        if get_provider_key("gemini"):
            return True, "imagen-3.0-generate-002", "gemini"
        if get_provider_key("openai"):
            return True, "dall-e-3", "openai"
        if get_provider_key("huggingface"):
            return True, "hf-flux-schnell", "huggingface"
        if get_provider_key("cloudflare"):
            return True, "cloudflare-flux-schnell", "cloudflare"
        return True, "pollinations-flux", "pollinations_free"

    return False, None, None


def normalize_chat_request(
    body: dict[str, Any],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Normalize prompt, presets, attachments, slash commands, and @agent mentions.

    Returns ``(state, early_error_response)``.
    """
    raw_prompt = body.get("prompt", "").strip()
    model = body.get("model") or get_current_model()
    history = body.get("history", [])
    project_path = body.get("project_path", "").strip()
    is_team_mode = bool(body.get("is_team_mode", False))
    lower_raw = raw_prompt.lower()
    is_deep_think = bool(body.get("is_deep_think", False)) or lower_raw.startswith(
        ("/deep", "/tot")
    )
    tot_strategy = "dfs" if lower_raw.startswith("/tot dfs") else "bfs"
    if lower_raw.startswith("/swarm"):
        is_team_mode = True
        is_deep_think = True
        raw_prompt = raw_prompt[len("/swarm") :].strip()
    elif lower_raw.startswith("/deep"):
        raw_prompt = raw_prompt[len("/deep") :].strip()
    elif lower_raw.startswith("/tot dfs"):
        raw_prompt = raw_prompt[len("/tot dfs") :].strip()
    elif lower_raw.startswith("/tot"):
        raw_prompt = raw_prompt[len("/tot") :].strip()

    active_collection_ids = [
        str(cid).strip()
        for cid in (
            body.get("collection_ids") or body.get("active_collection_ids") or []
        )
        if str(cid).strip()
    ]

    req_preset_id = str(body.get("preset_id") or "").strip()
    active_preset: dict[str, Any] | None = None
    preset_warnings: list[str] = []
    preset_mcp_allowlist: set[str] | None = None
    if req_preset_id:
        active_preset = _assistant_preset_store.get_preset(req_preset_id)
        if active_preset is None:
            preset_warnings.append(
                f"Assistant preset '{req_preset_id}' was not found; using standard routing."
            )
        else:
            if active_preset.get("base_model"):
                model = str(active_preset["base_model"]).strip() or model
            preset_col_ids = active_preset.get("collection_ids") or []
            if preset_col_ids:
                existing_col_ids: set[str] | None = None
                try:
                    existing_col_ids = {
                        str(c.get("id") or "").strip()
                        for c in _local_rag_store.list_collections()
                        if isinstance(c, dict)
                    }
                except Exception:
                    existing_col_ids = None
                for cid in preset_col_ids:
                    if existing_col_ids is not None and cid not in existing_col_ids:
                        preset_warnings.append(
                            f"Bound RAG collection '{cid}' is missing and was skipped."
                        )
                    elif cid not in active_collection_ids:
                        active_collection_ids.append(cid)
            preset_mcp_names = active_preset.get("mcp_server_names") or []
            if preset_mcp_names:
                enabled_mcp_names = {
                    str(s.get("name") or "").strip()
                    for s in load_mcp_servers()
                    if isinstance(s, dict) and bool(s.get("enabled"))
                }
                preset_mcp_allowlist = {
                    name for name in preset_mcp_names if name in enabled_mcp_names
                }

    if not raw_prompt and not body.get("attachments") and not active_collection_ids:
        return None, {"success": False, "error": "Prompt or attachment required"}
    if not raw_prompt:
        raw_prompt = "Please analyze and summarize the attached document(s)."

    images_for_ollama: list[str] = []
    image_att_notes: list[str] = []
    pending_doc_attachments: list[dict[str, Any]] = []
    attachments = body.get("attachments", [])
    req_session_id = str(body.get("session_id") or "default_session")
    vault = get_attachment_vault()
    if attachments and isinstance(attachments, list):
        for att in attachments:
            if not isinstance(att, dict):
                continue
            a_name = att.get("name") or att.get("filename") or "document"
            a_type = str(att.get("type") or "file").lower()
            att_id = att.get("attachment_id") or ""
            att_sid = str(att.get("session_id") or req_session_id)
            b64_img = att.get("image_base64")
            if (
                not b64_img
                and att_id
                and (a_type == "image" or a_type in _VAULT_IMAGE_EXTENSIONS)
            ):
                loaded = vault.load_image_base64(att_sid, att_id)
                if loaded:
                    b64_img = loaded[0]
            if b64_img:
                images_for_ollama.append(b64_img)
                image_att_notes.append(
                    f"[ATTACHED IMAGE: {a_name}] (Full-resolution visual inspection data attached)"
                )
            else:
                pending_doc_attachments.append(
                    {
                        "attachment_id": att_id,
                        "session_id": att_sid,
                        "name": a_name,
                        "type": a_type,
                        "fit_mode": str(
                            att.get("fit_mode") or att.get("recommended_fit_mode") or ""
                        ).lower(),
                        "token_estimate": int(att.get("token_estimate") or 0),
                        "char_count": int(att.get("char_count") or 0),
                        "rag_doc_id": str(att.get("rag_doc_id") or "").strip(),
                        "content": (att.get("content") or "").strip(),
                    }
                )

    ecc_cmd_eval = resolve_ecc_slash_command(raw_prompt)
    if ecc_cmd_eval and not is_team_mode:
        raw_prompt = (
            ecc_cmd_eval.get("arguments")
            or ecc_cmd_eval.get("desc")
            or f"Execute workflow {ecc_cmd_eval.get('cmd')}"
        )

    skill_cmd_eval = None
    if not ecc_cmd_eval and not is_team_mode and raw_prompt.strip().startswith("/"):
        cmd_head = raw_prompt.strip().split(None, 1)[0].lower()
        if cmd_head not in _BUILTIN_SLASH_PREFIXES:
            skill_cmd_eval = resolve_skill_slash_command(
                raw_prompt, _plugin_mgr, project_path=project_path
            )
            if skill_cmd_eval:
                raw_prompt = (
                    skill_cmd_eval.get("arguments")
                    or f"Apply the '{skill_cmd_eval['name']}' workflow cleanly in the active context."
                )
                _skill_learner.bump_skill_usage(
                    skill_cmd_eval["skill_id"], project_path=project_path
                )

    mention_res = resolve_agent_mentions(raw_prompt)
    mention_clean_query = mention_res.cleaned_prompt or raw_prompt

    return {
        "raw_prompt": raw_prompt,
        "model": model,
        "history": history,
        "project_path": project_path,
        "is_team_mode": is_team_mode,
        "is_deep_think": is_deep_think,
        "tot_strategy": tot_strategy,
        "active_collection_ids": active_collection_ids,
        "req_preset_id": req_preset_id,
        "active_preset": active_preset,
        "preset_warnings": preset_warnings,
        "preset_mcp_allowlist": preset_mcp_allowlist,
        "images_for_ollama": images_for_ollama,
        "image_att_notes": image_att_notes,
        "pending_doc_attachments": pending_doc_attachments,
        "vault": vault,
        "ecc_cmd_eval": ecc_cmd_eval,
        "skill_cmd_eval": skill_cmd_eval,
        "mention_res": mention_res,
        "mention_clean_query": mention_clean_query,
    }, None


def try_handle_team_mode(req: dict[str, Any]) -> dict[str, Any] | None:
    """Handle collaborative AI Team mode inside Chat when ``is_team_mode`` is enabled."""
    if not req["is_team_mode"]:
        return None
    project_path = req["project_path"]
    if not project_path or not Path(project_path).is_dir():
        return {
            "success": False,
            "error": "AI Team Mode requires an active project directory. Please select or browse for a project folder first.",
        }

    ensure_ollama_server()
    p_dir = Path(project_path).resolve()
    raw_prompt = req["raw_prompt"]
    model = req["model"]
    mention_res = req["mention_res"]
    mention_clean_query = req["mention_clean_query"]

    proj_context = get_project_codebase_context(
        p_dir, max_chars=14000, query=mention_clean_query
    )
    team_task = (
        f"Objective: {raw_prompt}\n\n"
        f"Project Workspace Directory: {p_dir}\n"
        f"Existing Codebase Content:\n{proj_context if proj_context else '[Workspace is currently empty - scaffold new project]'}\n\n"
        "Team Instructions: Carefully review the existing files and architectural layout above. "
        "Preserve existing architecture, dependencies, and code structure. "
        "Produce needed component updates, new files, and tests."
    )

    try:
        from research.multi_agent import MultiAgentTeam
    except ImportError:
        from multi_agent import MultiAgentTeam  # type: ignore[import-not-found,no-redef]

    chat_team_skills_ctx, chat_team_applied = _skill_learner.build_skills_context(
        mention_clean_query, base_catalog=SKILLS_CATALOG, max_chars=1400
    )
    team = MultiAgentTeam(model_name=model)
    res = team.run_collaborative_workflow(
        team_task,
        active_project_dir=p_dir,
        deep_think=True,
        max_quality_rounds=3,
        learned_skills_context=chat_team_skills_ctx,
        summoned_agents=mention_res.matched_agents,
    )
    for ma in mention_res.matched_agents:
        chat_team_applied.append(
            {
                "id": ma.get("id"),
                "name": f"@{ma.get('short_alias') or ma.get('id')} ({ma.get('name')})",
                "category": ma.get("category", "Agency Agent"),
                "usage_count": 1,
                "auto_learned": False,
                "is_agency_agent": True,
            }
        )

    saved_files = []
    for fname, code in (res.get("code_updates") or {}).items():
        try:
            fpath = p_dir / fname
            fpath.parent.mkdir(parents=True, exist_ok=True)
            fpath.write_text(code, encoding="utf-8")
            saved_files.append(fname)
        except Exception:
            _log.debug("try_handle_team_mode: failed writing %s", fname, exc_info=True)

    fipa_events = [
        {
            "sender": m.sender_role,
            "recipient": m.recipient_role,
            "performative": m.performative,
            "content": m.content,
            "timestamp": m.timestamp,
        }
        for m in getattr(team, "conversation_log", [])
    ]

    summary_lines = [
        "###  Autonomous AI Team Sprint Completed",
        f"**Objective:** {raw_prompt}",
        "",
        f"**Project Workspace:** `{p_dir}`",
        "",
        "####  Work Breakdown (PM Plan):",
        f"```text\n{res.get('plan', 'Sprint plan finalized.')}\n```",
        "",
        f"####  Files Created / Updated in Project ({len(saved_files)}):",
        "\n".join([f"- `{f}`" for f in saved_files])
        if saved_files
        else "- No code files written directly.",
        "",
        "####  QA Verification Verdict:",
        f"> {res.get('qa_verdict', 'QA Audit complete.')}",
    ]
    team_reply = "\n".join(summary_lines)
    return {
        "success": True,
        "is_team": True,
        "response": team_reply,
        "plan": res.get("plan", ""),
        "specialist_assets": res.get("specialist_assets", ""),
        "code_updates": res.get("code_updates", {}),
        "qa_verdict": res.get("qa_verdict", ""),
        "saved_files": saved_files,
        "messages": fipa_events,
        "applied_skills": chat_team_applied,
        "summoned_agents": res.get("summoned_agents", []),
        "learned_skill": res.get("learned_skill"),
        "workflow_worthy": bool(saved_files or len(team_reply) >= 200),
    }


def try_handle_image_synthesis(
    req: dict[str, Any],
    body: dict[str, Any],
) -> dict[str, Any] | None:
    """Intercept explicit or natural-language image synthesis requests."""
    raw_prompt: str = req["raw_prompt"]
    model: str = req["model"]
    stripped_prompt = raw_prompt.strip()
    prompt_is_image = stripped_prompt.startswith(
        ("/image ", "/img ", "/image\n", "/img\n")
    ) or stripped_prompt in ("/image", "/img")
    nat_img_prompt = (
        None
        if (
            req["is_team_mode"]
            or req["ecc_cmd_eval"]
            or req["skill_cmd_eval"]
            or body.get("attachments")
        )
        else _extract_natural_image_prompt(stripped_prompt)
    )

    is_img_model = False
    cfg = load_cloud_config()
    for cm in cfg.get("configured_models", []):
        if cm.get("model_name") == model and cm.get("model_type") == "image":
            is_img_model = True
            break
    if any(
        tok in model.lower()
        for tok in ("imagen", "dall-e", "flux", "z-image", "sdxl", "sd-turbo")
    ):
        is_img_model = True

    if (
        is_img_model
        and not prompt_is_image
        and not _looks_like_image_generation_request(stripped_prompt)
    ):
        local_models, _ = get_all_installed_local_models()
        text_candidates = [
            m["name"]
            for m in local_models
            if m.get("model_type") != "image"
            and not any(
                tok in m.get("name", "").lower()
                for tok in (
                    "imagen",
                    "dall-e",
                    "flux",
                    "sdxl",
                    "sd-turbo",
                    "stable-diffusion",
                )
            )
        ]
        suggestion_list = (
            ", ".join(f"`{name}`" for name in text_candidates[:4])
            or "`ternary-bonsai-2.5-27b-q2_0` or `llama3.2:3b`"
        )
        return {
            "success": True,
            "is_image": False,
            "image_model_warning": True,
            "response": (
                f"### ⚠️ Image Generation Model Active (`{model}`)\n\n"
                f'You asked a text/general question (`"{stripped_prompt[:100]}"`), '
                f"but **`{model}`** is an **Image Generation model** — it only generates pictures from visual descriptions.\n\n"
                "**How to proceed:**\n"
                f"- **To ask text / coding questions:** Switch the **Model** selector at the top bar to a chat/reasoning model (e.g. {suggestion_list}).\n"
                "- **To draw an image instead:** Start your prompt with `/image` (for example `/image a golden sunset over Colombo`)."
            ),
            "model": model,
        }

    if not (is_img_model or prompt_is_image or nat_img_prompt is not None):
        return None

    if prompt_is_image:
        clean_prompt = re.sub(r"^/(image|img)\s*", "", stripped_prompt).strip()
    elif nat_img_prompt is not None and not is_img_model:
        clean_prompt = nat_img_prompt.strip()
    else:
        clean_prompt = re.sub(r"^/(image|img)\s*", "", stripped_prompt).strip()

    if not clean_prompt:
        return {
            "success": True,
            "is_image": False,
            "response": (
                "###  AI Image Synthesis (`/image`)\n\n"
                "**Usage:** `/image <description of the image you want to create>`\n\n"
                "**Examples:**\n"
                "- `/image a majestic ancient oak tree in a misty forest at sunrise, 8k resolution`\n"
                "- `/image a futuristic cybernetic workstation with glowing holographic displays`\n"
                "- `/image serene tropical beach in Sri Lanka with turquoise waves and coconut palms`\n\n"
                "*(Note: Requires Google Imagen 3 or OpenAI DALL-E configured in the Cloud AI tab)*"
            ),
            "model": model,
        }

    has_img_gen, img_model, img_provider = check_image_generation_availability()
    if not has_img_gen:
        is_vision_model = any(
            v in model.lower() for v in ("llava", "moondream", "vision", "bakllava")
        )
        if is_vision_model:
            explanation = (
                f"The currently selected model **`{model}`** is a **Multimodal Vision Understanding model** (Image Input → Text Analysis).\n\n"
                f"-  **What `{model}` CAN do:** It can **inspect, analyze, and describe** images you upload. You can attach any image using the  paperclip button or drag-and-drop into chat, and ask questions about it!\n"
                f"- ❌ **What `{model}` CANNOT do:** It **cannot generate, synthesize, or draw new images** from text (Text → Image). Local Ollama models are autoregressive language transformers, not image synthesis/diffusion engines."
            )
        else:
            explanation = (
                f"The currently selected model **`{model}`** is a **Local Text & Code language model**.\n\n"
                "- ❌ Local Ollama language models **cannot generate or draw images**. Image synthesis requires an AI image generator (such as Google Imagen 3, Stable Diffusion, or DALL-E)."
            )
        return {
            "success": True,
            "is_image": False,
            "response": (
                f"###  Image Generation Not Supported by `{model}`\n\n"
                f"{explanation}\n\n---\n\n"
                "####  How to Enable Image Synthesis in HUGUR Studio:\n"
                "**Option 1: Install a Local Image Model (1-Click Install)**\n"
                "1. Navigate to the **Local AI Model Manager** tab.\n"
                "2. Under Recommended Models, click **Install Model** on **`sd-turbo`** (Stability AI 1-step diffusion) or **`stable-diffusion-v1-5`**.\n\n"
                "**Option 2: Connect a Cloud Image Generator**\n"
                "1. Navigate to the **3rd-Party Cloud AI & Image Generation** tab.\n"
                "2. Add your **Google Gemini API Key** (for **Google Imagen 3**) or **OpenAI Key** (for **DALL-E 3**).\n\n"
                f"Once installed or connected, return to chat and type:\n```text\n/image {clean_prompt}\n```\n"
                "HUGUR Studio will automatically synthesize and render your image directly in this chat!"
            ),
            "model": model,
        }

    sc_mgr = _get_active_sidecar_manager()
    target_image_model = str((img_model if not is_img_model else model) or "")
    local_img_tags = {m["name"].lower() for m in LOCAL_IMAGE_MODEL_CATALOG}
    cloud_img_tags = {m["name"].lower() for m in FREE_CLOUD_IMAGE_CATALOG}
    explicit_cloud_selected = is_img_model and (
        target_image_model.lower() in cloud_img_tags
        or any(tok in target_image_model.lower() for tok in ("imagen", "dall-e"))
    )
    use_local_sdcpp = (not explicit_cloud_selected) and (
        img_provider == "local_sdcpp"
        or (
            target_image_model.lower() in local_img_tags
            and find_sd_cpp_binary() is not None
            and bool(sc_mgr.list_installed_local_image_models())
        )
    )
    if use_local_sdcpp:
        ok_img, data_url_or_err, fpath, fname = sc_mgr.generate_image_local_sdcpp(
            clean_prompt, model_tag=target_image_model
        )
        if not ok_img and is_internet_enabled():
            ok_fb, uri_fb, fp_fb, fn_fb = generate_image_cloud(clean_prompt, model="")
            if ok_fb:
                ok_img, data_url_or_err, fpath, fname = ok_fb, uri_fb, fp_fb, fn_fb
                target_image_model = "Cloud Image (Auto Fallback)"
    else:
        ok_img, data_url_or_err, fpath, fname = generate_image_cloud(
            clean_prompt, model=target_image_model
        )
    if ok_img:
        return {
            "success": True,
            "is_image": True,
            "image_url": data_url_or_err,
            "image_path": fpath,
            "filename": fname,
            "prompt": clean_prompt,
            "model": target_image_model,
            "response": f'Generated image for: "{clean_prompt}" (`{target_image_model}`)',
        }
    return {
        "success": False,
        "error": f"Image generation failed: {data_url_or_err}",
    }


def try_handle_pc_automation(
    req: dict[str, Any],
    body: dict[str, Any],
    *,
    task_id: str | None = None,
) -> dict[str, Any] | None:
    """Handle natural-language PC automation intents and automation slash commands."""
    if not task_id:
        _sync_chat_abort_event.clear()

    raw_prompt: str = req["raw_prompt"]
    model: str = req["model"]
    is_team_mode: bool = req["is_team_mode"]

    stripped_auto = raw_prompt.strip()
    auto_sub_action = None
    clean_auto_prompt = stripped_auto

    m_slash_auto = re.match(
        r"^/(auto|mail|email|whatsapp|wa|telegram|tg|desktop|mouse|ui|youtube|yt|open|weather|web|search)(?:\s+([\s\S]*))?$",
        stripped_auto,
        flags=re.IGNORECASE,
    )
    if m_slash_auto:
        cmd_tok = m_slash_auto.group(1).lower()
        clean_auto_prompt = (m_slash_auto.group(2) or "").strip()
        cmd_map = {
            "auto": "auto",
            "mail": "mail",
            "email": "mail",
            "whatsapp": "whatsapp",
            "wa": "whatsapp",
            "telegram": "telegram",
            "tg": "telegram",
            "desktop": "desktop_control",
            "mouse": "desktop_control",
            "ui": "desktop_control",
            "youtube": "youtube",
            "yt": "youtube",
            "open": "open",
            "weather": "weather",
            "web": "web",
            "search": "web",
        }
        auto_sub_action = cmd_map.get(cmd_tok)

    try:
        auto_intent = parse_automation_intent(
            clean_auto_prompt, sub_action=auto_sub_action
        )
        if auto_intent is None or is_team_mode:
            return None
        kind = auto_intent.get("kind", "")
        append_log(
            f"[Automation] Intercepted PC automation '{kind}' for prompt: {clean_auto_prompt[:80]}"
        )
        pc_control_active = bool(
            runtime_state.desktop_control_enabled or body.get("pc_control_mode", False)
        )
        plan_fn, vision_fn, vision_mode, _ = _build_desktop_model_callbacks(model)

        if kind in ("telegram", "whatsapp"):
            info = (
                parse_telegram_intent(clean_auto_prompt)
                if kind == "telegram"
                else parse_whatsapp_intent(clean_auto_prompt)
            )
            recipient = info.get("username") or info.get("contact") or ""
            phone = info.get("phone", "")
            msg_body = info.get("message", "")
            if msg_body or kind == "telegram":
                _desktop_abort_event.clear()
                ctrl = DesktopController(
                    confirm=(lambda _r: True) if pc_control_active else None,
                    abort_event=_desktop_abort_event,
                )
                orch = DesktopOrchestrator(
                    controller=ctrl, plan_fn=plan_fn, vision_fn=vision_fn
                )
                orch_res = orch.prepare_messaging_send(
                    app=kind, recipient=recipient, phone=phone, message=msg_body
                )
                _store_pending_hitl(orch_res.pending_action)
                title = (
                    "Telegram Automation"
                    if kind == "telegram"
                    else "WhatsApp Automation"
                )
                icon = "✅" if orch_res.ok else "⚠️"
                detail_lines = [
                    f"App      : {kind.title()}",
                    f"Target   : {recipient or phone or '(select in app)'}",
                ]
                if msg_body:
                    detail_lines.append(f"Message  : {msg_body}")
                detail_lines.append(f"Status   : {orch_res.summary}")
                resp_md = (
                    f"### {icon} {title}\n\n```text\n"
                    + "\n".join(detail_lines)
                    + "\n```"
                )
                return {
                    "success": orch_res.ok,
                    "response": resp_md,
                    "model": "HUGUR Desktop Orchestrator",
                    "is_automation": True,
                    "automation_kind": kind,
                    "pending_confirmation": orch_res.pending_action,
                    "desktop_steps": orch_res.steps,
                }

        if kind == "desktop_control":
            if not pc_control_active:
                return {
                    "success": True,
                    "response": (
                        "### 🛡️ PC Control Mode Required\n\n"
                        "Mouse, keyboard, and screen automation requires **PC Control Mode** to be enabled.\n\n"
                        "Toggle **PC Control** ON in the chat toolbar above (confirming local mouse/keyboard access) and retry your instruction."
                    ),
                    "model": "HUGUR Desktop Orchestrator",
                    "is_automation": True,
                    "automation_kind": "desktop_control",
                    "requires_pc_control": True,
                }
            _desktop_abort_event.clear()
            ctrl = DesktopController(
                confirm=lambda _r: True, abort_event=_desktop_abort_event
            )
            orch = DesktopOrchestrator(
                controller=ctrl, plan_fn=plan_fn, vision_fn=vision_fn
            )
            orch_res = orch.run_goal(clean_auto_prompt)
            _store_pending_hitl(orch_res.pending_action)
            icon = "✅" if orch_res.ok else "⚠️"
            step_lines = [
                f"{s.get('step')}. {s.get('action')} -> {s.get('reason') or ('OK' if s.get('ok') else s.get('error', 'Failed'))}"
                for s in orch_res.steps
            ]
            trace_txt = "\n".join(step_lines) if step_lines else orch_res.summary
            resp_md = (
                f"### {icon} Desktop UI Control ({vision_mode.title()} Mode)\n\n"
                f"{orch_res.summary}\n\n"
                f"```text\n{trace_txt}\n```"
            )
            return {
                "success": orch_res.ok,
                "response": resp_md,
                "model": "HUGUR Desktop Orchestrator",
                "is_automation": True,
                "automation_kind": "desktop_control",
                "pending_confirmation": orch_res.pending_action,
                "desktop_steps": orch_res.steps,
                "vision_used": orch_res.vision_used,
            }

        buf_stream = io.StringIO()
        ok_auto, msg_auto = execute_automation_task(
            clean_auto_prompt,
            sub_action=auto_sub_action,
            stream=buf_stream,
            model_fn=plan_fn,
        )
        kind_titles = {
            "whatsapp": "WhatsApp Automation",
            "telegram": "Telegram Automation",
            "email": "Email Compose Automation",
            "web_search": "Web & Media Search",
            "web_knowledge": "Web Knowledge Search",
            "open_app": "Desktop Application",
            "notepad_type": "Notepad Automation",
            "open_folder": "File Explorer",
            "open_url": "Web Navigation",
            "clipboard": "Clipboard Action",
            "weather": "Live Weather Telemetry",
            "antigravity": "Antigravity Autonomous IDE",
        }
        action_title = kind_titles.get(kind, "PC Automation")
        status_icon = "✅" if ok_auto else "⚠️"
        resp_md = (
            f"### {status_icon} {action_title}\n\n"
            f"```text\n{msg_auto}\n```\n\n"
            "*(Action executed safely on local workstation)*"
        )
        return {
            "success": True,
            "response": resp_md,
            "model": "HUGUR PC Automation Assistant",
            "is_automation": True,
            "automation_kind": kind,
        }
    except Exception as auto_exc:
        append_log(f"[Automation] Error evaluating automation: {auto_exc}")
    return None


def try_handle_git_and_terminal(
    req: dict[str, Any],
    body: dict[str, Any],
    *,
    diag_fn: Callable[[dict[str, Any]], dict[str, Any]] = run_pc_diagnostic_action,
) -> dict[str, Any] | None:
    """Handle Git/GitHub workflows, terminal commands, and live PC diagnostics."""
    raw_prompt: str = req["raw_prompt"]
    project_path: str = req["project_path"]
    is_team_mode: bool = req["is_team_mode"]
    ecc_cmd_eval = req["ecc_cmd_eval"]
    pc_control_active = bool(
        runtime_state.desktop_control_enabled or body.get("pc_control_mode", False)
    )

    try:
        gh_intent = github_tools.detect_github_intent(raw_prompt)
        if gh_intent is not None and not is_team_mode and not ecc_cmd_eval:
            op = gh_intent.get("op", "status")
            if gh_intent.get("read_only"):
                if op == "ci":
                    gh_res = github_tools.get_github_ci_report(project_path)
                elif op == "prs":
                    gh_res = github_tools.get_github_prs_report(project_path)
                elif op == "deps":
                    gh_res = github_tools.audit_dependency_manifest(project_path)
                elif op == "release_radar":
                    gh_res = github_tools.get_release_radar_report(project_path)
                elif op == "scope_creep":
                    gh_res = github_tools.analyze_diff_scope_creep(
                        project_path,
                        stated_intent=str(gh_intent.get("intent") or ""),
                    )
                elif op == "archaeology":
                    gh_res = github_tools.get_git_file_archaeology(
                        str(gh_intent.get("file_path") or ""),
                        project_path=project_path,
                    )
                else:
                    gh_res = github_tools.get_git_status_report(project_path)
                return {
                    "success": bool(gh_res.get("success", True)),
                    "response": gh_res.get("markdown")
                    or gh_res.get("error")
                    or "Git status checked.",
                    "visual_data": gh_res,
                    "model": "HUGUR GitHub & Git Engine",
                    "project_path": project_path,
                }
            action_id = f"gh_{int(time.time() * 1000)}"
            spec = {**gh_intent, "project_path": project_path}
            desc_map = {
                "create_repo": f"Create GitHub repository '{spec.get('repo_name') or Path(project_path or '.').name}' ({'Private' if spec.get('private', True) else 'Public'}) and link origin",
                "create_branch": f"Create and checkout new Git branch '{spec.get('branch_name', '')}'",
                "switch_branch": f"Switch Git branch to '{spec.get('branch_name', '')}'",
                "pull": "Pull latest commits from remote origin (git pull)",
                "push": f"Push local branch to origin ({spec.get('commit_message') or 'current commits'})",
                "create_pr": f"Create Pull Request: '{spec.get('title', 'Update')}'",
            }
            pending_gh = {
                "action_id": action_id,
                "kind": "github_action",
                "app": "GitHub / Git",
                "step_description": desc_map.get(op, f"Execute GitHub operation: {op}"),
                "spec": spec,
            }
            _store_pending_hitl(pending_gh)
            return {
                "success": True,
                "response": f"### GitHub Action Ready for Approval\n\n- **Operation**: `{op}`\n- **Workspace**: `{project_path or Path.cwd()}`\n- Click **Approve & Execute** below to run safely.",
                "model": "HUGUR GitHub & Git Engine",
                "pending_confirmation": pending_gh,
                "project_path": project_path,
            }
    except Exception as gh_exc:
        append_log(f"[GitHub] Error evaluating GitHub intent: {gh_exc}")

    try:
        term_intent = terminal_executor.detect_terminal_intent(raw_prompt)
        if term_intent is not None and not is_team_mode and not ecc_cmd_eval:
            sh_kind = term_intent.get("shell", "powershell")
            cmd_str = term_intent.get("command", "")
            term_res = terminal_executor.run_terminal_task(
                command=cmd_str,
                shell_kind=sh_kind,
                cwd=project_path or None,
                approved=pc_control_active,
            )
            if term_res.get("needs_confirmation"):
                action_id = f"term_{int(time.time() * 1000)}"
                pending_term = {
                    "action_id": action_id,
                    "kind": "terminal_command",
                    "app": f"{sh_kind.upper()} Terminal",
                    "step_description": f"Run `{cmd_str}` in `{project_path or Path.cwd()}`",
                    "spec": {
                        "command": cmd_str,
                        "shell": sh_kind,
                        "cwd": project_path or "",
                        "prefix": terminal_executor.extract_permission_prefix(cmd_str),
                        "is_dev_server": terminal_executor.is_dev_server_command(
                            cmd_str
                        ),
                    },
                }
                _store_pending_hitl(pending_term)
                return {
                    "success": True,
                    "response": f"### {sh_kind.upper()} Terminal Permission Required\n\n```text\n{cmd_str}\n```\n\nChoose **Allow Once**, **Allow for Project**, or enter a custom command/reply in the prompt bar below.",
                    "model": "HUGUR Terminal Runner",
                    "pending_confirmation": pending_term,
                    "project_path": project_path,
                }
            return {
                "success": bool(term_res.get("success", True)),
                "response": term_res.get("markdown")
                or term_res.get("error")
                or "Terminal task finished.",
                "visual_data": term_res,
                "model": "HUGUR Terminal Runner",
                "project_path": project_path,
            }
    except Exception as term_exc:
        append_log(f"[Terminal] Error running terminal task: {term_exc}")

    try:
        diag_intent = pc_diagnostics.detect_pc_diagnostic_intent(raw_prompt)
        if diag_intent is not None and not is_team_mode and not ecc_cmd_eval:
            diag_res = diag_fn(diag_intent)
            diag_md = (
                diag_res.get("markdown")
                or diag_res.get("error")
                or "No telemetry returned."
            )
            return {
                "success": bool(diag_res.get("success", True)),
                "response": diag_md,
                "visual_data": diag_res,
                "model": "HUGUR Live System Telemetry",
                "is_pc_diagnostic": True,
                "diagnostic_kind": diag_res.get("kind", diag_intent.get("kind")),
                "project_path": project_path,
            }
    except Exception as diag_exc:
        append_log(f"[Diagnostics] Error running PC diagnostic: {diag_exc}")

    return None
