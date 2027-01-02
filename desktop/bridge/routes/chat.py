# ruff: noqa: E402
"""Bridge HTTP route handlers for the `chat` domain namespace."""

from __future__ import annotations

import base64
import math
import os
import re
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from ..auth import _get_adaptive_budget
from ..chat_jobs import _chat_job_manager
from ..chat_pipeline import _is_ephemeral_request
from ..controllers.chat import (
    handle_chat,
    handle_chat_compare_merge,
    handle_chat_followups,
    handle_chat_stream,
    handle_chat_submit,
    handle_chat_title,
    handle_close_ephemeral_session,
    handle_promote_chat_session,
)
from ..controllers.sessions import (
    handle_session_archive,
    handle_session_branch_delete,
    handle_session_branch_fork,
    handle_session_branch_patch,
    handle_session_branch_switch,
    handle_session_clone,
    handle_session_dag_get,
    handle_session_import,
    handle_session_turn_delete,
    handle_session_turn_patch,
    handle_sessions_archive_all,
    handle_sessions_unarchive_all,
)
from ..lazy import (
    _MAX_PARSE_FILE_BODY,
    _VAULT_IMAGE_EXTENSIONS,
    _VAULT_SAFE_THUMBNAIL_MIMES,
    _attachment_vault_mod,
    _local_rag_store,
    append_log,
    ephemeral_policy,
    fetch_url_text,
    get_attachment_vault,
    is_cloud_model,
    is_internet_enabled,
    sanitize_session_id,
)
from ..logging_store import _log
from ..models_service import (
    _compute_local_rag_embeddings,
    get_current_model,
    get_rag_char_budget,
    get_rag_settings,
    is_vision_model_installed,
)
from ..presets import _sync_chat_abort_event
from ..router import RouteContext, RouteRegistry


def get_chat_status(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    task_id = query_params.get("task_id", [""])[0]
    job = _chat_job_manager.get_job(task_id)
    if job:
        self._send_json({"success": True, "task": job})
    else:
        self._send_json(
            {"success": False, "error": f"Job not found: {task_id}"}, status=404
        )


def get_chat_stream(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    task_id = query_params.get("task_id", [""])[0]
    try:
        offset = max(0, int(query_params.get("offset", ["0"])[0] or "0"))
    except ValueError:
        offset = 0
    handle_chat_stream(self, task_id, offset=offset)


def get_chat_jobs(self: Any, ctx: RouteContext) -> None:
    self._send_json({"success": True, "jobs": _chat_job_manager.list_jobs()})


def get_path_startswith_api_chat_attachments(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    parts = [p for p in path[len("/api/chat/attachments/") :].split("/") if p]
    if len(parts) == 3 and parts[2] in ("thumbnail", "preview"):
        sess_id, att_id, kind = parts
        vault = get_attachment_vault()
        try:
            if kind == "thumbnail":
                thumb = vault.load_thumbnail_bytes(sess_id, att_id)
                if not thumb:
                    self._send_json(
                        {
                            "success": False,
                            "error": "Attachment thumbnail not found",
                        },
                        status=404,
                    )
                    return
                img_bytes, raw_mime = thumb
                mime_t = str(raw_mime or "").strip().lower()
                if (
                    "\r" in mime_t
                    or "\n" in mime_t
                    or mime_t not in _VAULT_SAFE_THUMBNAIL_MIMES
                ):
                    self._send_json(
                        {
                            "success": False,
                            "error": "Unsupported attachment thumbnail media type",
                        },
                        status=415,
                    )
                    return
                self.send_response(200)
                self.send_header("Content-Type", mime_t)
                self.send_header("Content-Length", str(len(img_bytes)))
                self.send_header("Cache-Control", "private, max-age=3600")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header(
                    "Content-Security-Policy", "default-src 'none'; sandbox"
                )
                self._send_cors_headers()
                self.end_headers()
                self.wfile.write(img_bytes)
                return
            else:
                meta = vault.get_metadata(sess_id, att_id)
                if not meta:
                    self._send_json(
                        {"success": False, "error": "Attachment not found"},
                        status=404,
                    )
                    return
                safe_meta = {
                    k: v
                    for k, v in meta.items()
                    if k not in ("original_file", "thumb_file")
                }
                self._send_json({"success": True, "attachment": safe_meta})
                return
        except _attachment_vault_mod.VaultSecurityError as exc:
            self._send_json({"success": False, "error": str(exc)}, status=400)
            return
    self._send_json(
        {"success": False, "error": "Invalid attachment endpoint"}, status=404
    )


def _parse_non_negative_int_query_param(
    query_params: dict[str, list[str]],
    name: str,
    default: int,
) -> tuple[int | None, str | None]:
    if name not in query_params:
        return default, None
    raw_list = query_params.get(name) or []
    raw = str(raw_list[0]).strip() if raw_list else ""
    if not raw or not re.fullmatch(r"-?\d+", raw):
        return None, f"Invalid {name} parameter. Must be a non-negative integer."
    val = int(raw)
    if val < 0:
        return None, f"Invalid {name} parameter. Must be a non-negative integer."
    return val, None


def get_sessions(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    status_filter = (
        (query_params.get("status", ["active"])[0] or "active").strip().lower()
    )
    if status_filter not in ("active", "archived", "all"):
        self._send_json(
            {
                "success": False,
                "error": "Invalid status parameter. Must be 'active', 'archived', or 'all'.",
            },
            status=400,
        )
        return

    default_limit = int(getattr(_chat_job_manager, "DEFAULT_SESSIONS_LIMIT", 200))
    max_limit = int(getattr(_chat_job_manager, "MAX_SESSIONS_LIMIT", 500))

    parsed_limit, limit_err = _parse_non_negative_int_query_param(
        query_params, "limit", default_limit
    )
    if limit_err is not None or parsed_limit is None:
        self._send_json(
            {"success": False, "error": limit_err or "Invalid limit parameter."},
            status=400,
        )
        return
    limit = min(parsed_limit, max_limit)

    parsed_offset, offset_err = _parse_non_negative_int_query_param(
        query_params, "offset", 0
    )
    if offset_err is not None or parsed_offset is None:
        self._send_json(
            {"success": False, "error": offset_err or "Invalid offset parameter."},
            status=400,
        )
        return
    offset = parsed_offset

    include_messages_raw = (
        (query_params.get("include_messages", [""])[0] or "").strip().lower()
    )
    include_messages = include_messages_raw in ("1", "true", "yes")

    page_items, total = _chat_job_manager.list_session_summaries(
        status=status_filter,
        limit=limit,
        offset=offset,
    )

    if include_messages:
        sess_list: list[dict[str, Any]] = []
        for sid, _summary in page_items:
            try:
                loaded = _chat_job_manager.load_flat_session(sid)
                if isinstance(loaded, dict):
                    sess_list.append(loaded)
            except Exception:
                _log.debug(
                    "PAIBridgeHandler.do_GET /api/sessions include_messages load failed",
                    exc_info=True,
                )
    else:
        sess_list = [summary for _sid, summary in page_items]

    self._send_json(
        {
            "success": True,
            "sessions": sess_list,
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": (offset + len(page_items)) < total,
        }
    )


def get_path_startswith_api_sessions_and_path_endswith_dag(
    self: Any, ctx: RouteContext
) -> None:
    path = ctx.path
    query_params = ctx.query_params
    handle_session_dag_get(self, path, query_params=query_params)


def post_chat(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_chat(self, body)


def post_chat_submit(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_chat_submit(self, body)


def post_chat_compare_merge(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_chat_compare_merge(self, body)


def post_chat_followups(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_chat_followups(self, body)


def post_chat_sessions_promote(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_promote_chat_session(self, body)


def post_chat_sessions_ephemeral_close(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_close_ephemeral_session(self, body)


def post_chat_title(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_chat_title(self, body)


def post_chat_abort(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    task_id = str(body.get("task_id") or "").strip() if isinstance(body, dict) else ""
    if task_id:
        cancelled = _chat_job_manager.cancel_job(task_id)
        append_log(
            f"[Chat] Client requested task-scoped cancellation of chat (task_id={task_id}, cancelled={cancelled})."
        )
        aborted = bool(cancelled)
    else:
        _sync_chat_abort_event.set()
        append_log("[Chat] Client requested legacy anonymous synchronous chat abort.")
        aborted = True
    self._send_json({"success": True, "aborted": aborted, "task_id": task_id})
    return


def post_chat_parse_file(self: Any, ctx: RouteContext) -> None:
    body = ctx.body

    fname = body.get("name") or body.get("filename") or "document.txt"
    session_id = body.get("session_id") or "default_session"
    source = body.get("source") or "picker"
    declared_mime = body.get("mime_type") or body.get("type") or None
    req_model = str(body.get("model") or get_current_model() or "").strip()
    b64_data = body.get("base64") or body.get("data") or ""
    if b64_data:
        if "," in b64_data:
            b64_data = b64_data.split(",", 1)[1]
        try:
            raw_bytes = base64.b64decode(b64_data)
        except Exception as exc:
            self._send_json(
                {"success": False, "error": f"Invalid base64 payload: {exc}"},
                status=400,
            )
            return
    else:
        raw_text = body.get("content", "")
        raw_bytes = raw_text.encode("utf-8")

    ext = os.path.splitext(fname)[1].lower().lstrip(".")
    if ext in _VAULT_IMAGE_EXTENSIONS and not is_vision_model_installed():
        self._send_json(
            {
                "success": False,
                "filename": fname,
                "error": (
                    "Image attachment disabled: No Vision Model is currently available. "
                    "Install a local vision model (e.g. gemma3:12b, qwen2.5vl, llama3.2-vision, llava) "
                    "or configure a cloud vision API key before attaching images."
                ),
                "code": "VISION_MODEL_REQUIRED",
            },
            status=400,
        )
        return

    try:
        active_ctx = _get_adaptive_budget(
            is_cloud=bool(is_cloud_model(req_model)),
            deep_mode=False,
            has_project=False,
        ).num_ctx
    except Exception:
        _log.debug(
            "/api/chat/parse_file: fallback context window for %s",
            req_model,
            exc_info=True,
        )
        active_ctx = 16384

    try:
        is_ephemeral = _is_ephemeral_request(body)
        if is_ephemeral and session_id:
            ephemeral_policy.register_ephemeral_session(session_id)
        vault = get_attachment_vault()
        meta = vault.save_attachment(
            session_id=session_id,
            filename=fname,
            raw_bytes=raw_bytes,
            declared_mime=declared_mime,
            context_window=active_ctx,
            source=source,
            ephemeral=is_ephemeral,
        )
        resp_payload: dict[str, Any] = {
            "success": True,
            "attachment_id": meta["attachment_id"],
            "session_id": meta["session_id"],
            "filename": meta["filename"],
            "type": meta["type"],
            "mime_type": meta["mime_type"],
            "size": meta["size"],
            "char_count": meta["char_count"],
            "token_estimate": meta["token_estimate"],
            "estimated_tokens": meta["token_estimate"],
            "truncated": False,
            "truncation_reason": "",
            "total_sheets": meta["sheet_count"] or None,
            "parsed_sheets": meta["sheet_count"] or None,
            "page_count": meta["page_count"],
            "sheet_count": meta["sheet_count"],
            "chunk_count": meta["chunk_count"],
            "fit_mode": meta["fit_mode"],
            "recommended_fit_mode": meta["recommended_fit_mode"],
            "exceeds_window": meta["exceeds_window"],
            "context_window": meta["context_window"],
            "thumbnail_url": meta["thumbnail_url"],
            "preview_url": meta["preview_url"],
            "preview": meta["preview"],
            "source": meta["source"],
            "vault_saved": bool(meta.get("vault_saved", not is_ephemeral)),
            "ephemeral": is_ephemeral,
            "storage": meta.get("storage", "memory" if is_ephemeral else "disk"),
        }
        if (
            not is_ephemeral
            and meta.get("type") != "image"
            and (
                int(meta.get("char_count") or 0) > get_rag_char_budget()
                or bool(body.get("index_for_rag", False))
                or bool((body.get("collection_id") or "").strip())
            )
        ):
            try:
                doc_text = (
                    vault.load_document_text(meta["session_id"], meta["attachment_id"])
                    or ""
                )
                if doc_text.strip():
                    rag_cfg = get_rag_settings()
                    idx_meta = _local_rag_store.index_document(
                        filename=meta.get("filename") or fname,
                        text=doc_text,
                        file_type=meta.get("type") or "txt",
                        collection_id=(body.get("collection_id") or "").strip() or None,
                        session_id=str(meta.get("session_id") or "").strip(),
                        embed_fn=_compute_local_rag_embeddings,
                        chunk_size=rag_cfg["chunk_size"],
                        chunk_overlap=rag_cfg["chunk_overlap"],
                    )
                    resp_payload["rag_doc_id"] = idx_meta["id"]
                    resp_payload["chunk_count"] = max(
                        int(meta.get("chunk_count") or 0),
                        int(idx_meta.get("chunk_count") or 0),
                    )
                    resp_payload["auto_rag"] = True
                    resp_payload["retrieval_mode"] = idx_meta["retrieval_mode"]
                    resp_payload["embedding_model"] = idx_meta["embedding_model"]
            except Exception as exc:
                _log.debug(
                    "/api/chat/parse_file: auto-RAG indexing failed: %s",
                    exc,
                    exc_info=True,
                )
        self._send_json(resp_payload)
    except _attachment_vault_mod.VaultSecurityError as exc:
        self._send_json(
            {"success": False, "filename": fname, "error": str(exc)}, status=400
        )
    except Exception as exc:
        self._send_json(
            {
                "success": False,
                "filename": fname,
                "error": f"Failed to persist attachment: {exc}",
            },
            status=500,
        )


def post_chat_attach_url(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    raw_url = str(body.get("url") or "").strip()
    session_id = body.get("session_id") or "default_session"
    req_model = str(body.get("model") or get_current_model() or "").strip()

    if not raw_url:
        self._send_json(
            {
                "success": False,
                "code": "INVALID_URL",
                "error": "Please provide a webpage URL to attach.",
            },
            status=400,
        )
        return

    if not is_internet_enabled():
        self._send_json(
            {
                "success": False,
                "code": "INTERNET_DISABLED",
                "error": (
                    "Internet access is disabled in HUGUR settings. "
                    "Enable Online mode to attach web pages."
                ),
            },
            status=403,
        )
        return

    target_url = raw_url
    if target_url.lower().startswith("www."):
        target_url = "https://" + target_url
    parsed_url = urllib.parse.urlparse(target_url)
    if parsed_url.scheme not in ("http", "https") or not parsed_url.hostname:
        self._send_json(
            {
                "success": False,
                "code": "INVALID_URL",
                "error": "Invalid URL: only public http:// and https:// webpage URLs are supported.",
            },
            status=400,
        )
        return

    ok_fetch, fetched_text_or_err = fetch_url_text(
        target_url, max_chars=256 * 1024, timeout=8.0
    )
    if not ok_fetch:
        err_msg = str(fetched_text_or_err or "Failed to fetch URL.").strip()
        err_lower = err_msg.lower()
        if "internet access is disabled" in err_lower:
            status_code = 403
            err_code = "INTERNET_DISABLED"
        elif "rejected by outbound policy" in err_lower:
            status_code = 403
            err_code = "URL_POLICY_REJECTED"
        elif "invalid url" in err_lower:
            status_code = 400
            err_code = "INVALID_URL"
        else:
            status_code = 400
            err_code = "URL_FETCH_FAILED"
        self._send_json(
            {
                "success": False,
                "url": target_url,
                "code": err_code,
                "error": err_msg,
            },
            status=status_code,
        )
        return

    extracted_text = str(fetched_text_or_err or "").strip()
    if not extracted_text:
        self._send_json(
            {
                "success": False,
                "url": target_url,
                "code": "EMPTY_PAGE",
                "error": "No readable text content was extracted from this webpage.",
            },
            status=400,
        )
        return

    host_part = parsed_url.netloc or parsed_url.hostname or "webpage"
    path_part = (parsed_url.path or "").strip("/")
    display_name = f"{host_part}/{path_part}" if path_part else host_part
    if len(display_name) > 120:
        display_name = display_name[:117] + "..."
    safe_slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", display_name).strip("._-")
    if not safe_slug:
        safe_slug = "webpage"
    safe_filename = f"{safe_slug[:120]}.txt"

    stored_text = f"Source URL: {target_url}\n\n{extracted_text}"
    raw_bytes = stored_text.encode("utf-8")

    try:
        active_ctx = _get_adaptive_budget(
            is_cloud=bool(is_cloud_model(req_model)),
            deep_mode=False,
            has_project=False,
        ).num_ctx
    except Exception:
        _log.debug(
            "/api/chat/attach_url: fallback context window for %s",
            req_model,
            exc_info=True,
        )
        active_ctx = 16384

    try:
        is_ephemeral = _is_ephemeral_request(body)
        if is_ephemeral and session_id:
            ephemeral_policy.register_ephemeral_session(session_id)
        vault = get_attachment_vault()
        meta = vault.save_attachment(
            session_id=session_id,
            filename=safe_filename,
            raw_bytes=raw_bytes,
            declared_mime="text/plain",
            context_window=active_ctx,
            source="url",
            ephemeral=is_ephemeral,
        )
        resp_payload: dict[str, Any] = {
            "success": True,
            "attachment_id": meta["attachment_id"],
            "session_id": meta["session_id"],
            "filename": meta["filename"],
            "display_name": display_name,
            "url": target_url,
            "type": meta["type"],
            "mime_type": meta["mime_type"],
            "size": meta["size"],
            "char_count": meta["char_count"],
            "token_estimate": meta["token_estimate"],
            "estimated_tokens": meta["token_estimate"],
            "truncated": False,
            "truncation_reason": "",
            "total_sheets": None,
            "parsed_sheets": None,
            "page_count": meta["page_count"],
            "sheet_count": meta["sheet_count"],
            "chunk_count": meta["chunk_count"],
            "fit_mode": meta["fit_mode"],
            "recommended_fit_mode": meta["recommended_fit_mode"],
            "exceeds_window": meta["exceeds_window"],
            "context_window": meta["context_window"],
            "thumbnail_url": meta["thumbnail_url"],
            "preview_url": meta["preview_url"],
            "preview": meta["preview"],
            "source": "url",
            "vault_saved": bool(meta.get("vault_saved", not is_ephemeral)),
            "ephemeral": is_ephemeral,
            "storage": meta.get("storage", "memory" if is_ephemeral else "disk"),
        }
        if (
            not is_ephemeral
            and int(meta.get("char_count") or 0) > get_rag_char_budget()
        ):
            try:
                doc_text = (
                    vault.load_document_text(meta["session_id"], meta["attachment_id"])
                    or ""
                )
                if doc_text.strip():
                    rag_cfg = get_rag_settings()
                    idx_meta = _local_rag_store.index_document(
                        filename=display_name,
                        text=doc_text,
                        file_type="txt",
                        collection_id=None,
                        session_id=str(meta.get("session_id") or "").strip(),
                        embed_fn=_compute_local_rag_embeddings,
                        chunk_size=rag_cfg["chunk_size"],
                        chunk_overlap=rag_cfg["chunk_overlap"],
                    )
                    resp_payload["rag_doc_id"] = idx_meta["id"]
                    resp_payload["chunk_count"] = max(
                        int(meta.get("chunk_count") or 0),
                        int(idx_meta.get("chunk_count") or 0),
                    )
                    resp_payload["auto_rag"] = True
                    resp_payload["retrieval_mode"] = idx_meta["retrieval_mode"]
                    resp_payload["embedding_model"] = idx_meta["embedding_model"]
            except Exception as exc:
                _log.debug(
                    "/api/chat/attach_url: auto-RAG indexing failed: %s",
                    exc,
                    exc_info=True,
                )
        self._send_json(resp_payload)
    except _attachment_vault_mod.VaultSecurityError as exc:
        self._send_json(
            {
                "success": False,
                "url": target_url,
                "code": "VAULT_ERROR",
                "error": str(exc),
            },
            status=400,
        )
    except Exception:
        _log.debug(
            "/api/chat/attach_url: failed to persist URL attachment for %s",
            target_url,
            exc_info=True,
        )
        self._send_json(
            {
                "success": False,
                "url": target_url,
                "code": "PERSIST_FAILED",
                "error": "Failed to save webpage attachment to local vault.",
            },
            status=500,
        )


def post_chat_attachments_delete(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    vault = get_attachment_vault()
    session_id = body.get("session_id")
    session_ids = body.get("session_ids")
    attachment_id = body.get("attachment_id")
    clear_all = bool(body.get("clear_all", False))
    keep_ids = body.get("keep_session_ids")
    explicit_confirm = body.get("confirm") is True
    try:
        if clear_all:
            if not explicit_confirm:
                self._send_json(
                    {
                        "success": False,
                        "needs_confirmation": True,
                        "error": "Explicit confirmation required (confirm: true) to clear all attachment vaults.",
                    },
                    status=403,
                )
                return
            removed = vault.clear_all_sessions(
                keep_session_ids=keep_ids if isinstance(keep_ids, list) else None
            )
            self._send_json({"success": True, "removed_sessions": removed})
        elif session_ids is not None:
            max_batch_sessions = 500
            if not isinstance(session_ids, list) or len(session_ids) == 0:
                self._send_json(
                    {
                        "success": False,
                        "error": "session_ids must be a non-empty list of session IDs.",
                    },
                    status=400,
                )
                return
            if len(session_ids) > max_batch_sessions:
                self._send_json(
                    {
                        "success": False,
                        "error": f"Too many session_ids in one batch (max {max_batch_sessions}).",
                    },
                    status=400,
                )
                return
            if not explicit_confirm:
                self._send_json(
                    {
                        "success": False,
                        "needs_confirmation": True,
                        "error": "Explicit confirmation required (confirm: true) to delete multiple session attachment vaults.",
                    },
                    status=403,
                )
                return
            removed_sessions = 0
            failed_session_ids: list[str] = []
            seen_sids: set[str] = set()
            for raw_sid in session_ids:
                if not isinstance(raw_sid, str) or not raw_sid.strip():
                    failed_session_ids.append(str(raw_sid))
                    continue
                sid = raw_sid.strip()
                if sid in seen_sids:
                    continue
                seen_sids.add(sid)
                try:
                    sanitize_session_id(sid)
                    ses_dir_candidate = (
                        vault._safe_session_dir(sid, create=False)
                        if callable(getattr(vault, "_safe_session_dir", None))
                        else None
                    )
                    ses_dir = (
                        ses_dir_candidate
                        if isinstance(ses_dir_candidate, Path)
                        else None
                    )
                    existed_before = bool(ses_dir is not None and ses_dir.is_dir())
                    removed_attachments = vault.delete_session(sid)
                    if ses_dir is not None and ses_dir.exists():
                        failed_session_ids.append(sid)
                    elif existed_before or (
                        isinstance(removed_attachments, int) and removed_attachments > 0
                    ):
                        removed_sessions += 1
                except (
                    _attachment_vault_mod.VaultSecurityError,
                    OSError,
                    RuntimeError,
                ):
                    failed_session_ids.append(sid)
            self._send_json(
                {
                    "success": len(failed_session_ids) == 0,
                    "removed_sessions": removed_sessions,
                    "failed_session_ids": failed_session_ids,
                }
            )
        elif session_id and attachment_id:
            deleted = vault.delete_attachment(str(session_id), str(attachment_id))
            self._send_json({"success": True, "deleted": deleted})
        elif session_id:
            if not explicit_confirm:
                self._send_json(
                    {
                        "success": False,
                        "needs_confirmation": True,
                        "error": "Explicit confirmation required (confirm: true) to delete an entire session attachment vault.",
                    },
                    status=403,
                )
                return
            removed = vault.delete_session(str(session_id))
            self._send_json({"success": True, "removed_attachments": removed})
        else:
            self._send_json(
                {
                    "success": False,
                    "error": "Specify session_id, session_ids, attachment_id, or clear_all",
                },
                status=400,
            )
    except _attachment_vault_mod.VaultSecurityError as exc:
        self._send_json({"success": False, "error": str(exc)}, status=400)


def post_sessions_import(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    handle_session_import(self, body)


def post_sessions_archive_all(self: Any, ctx: RouteContext) -> None:
    handle_sessions_archive_all(self)


def post_sessions_unarchive_all(self: Any, ctx: RouteContext) -> None:
    handle_sessions_unarchive_all(self)


def post_path_startswith_api_sessions_and_path_endswith_archive(
    self: Any, ctx: RouteContext
) -> None:
    path = ctx.path
    body = ctx.body or {}
    handle_session_archive(self, path, body)


def post_path_startswith_api_sessions_and_path_endswith_branches_switch(
    self: Any, ctx: RouteContext
) -> None:
    path = ctx.path
    body = ctx.body or {}
    handle_session_branch_switch(self, path, body)


def post_path_startswith_api_sessions_and_path_endswith_branches_fork(
    self: Any, ctx: RouteContext
) -> None:
    path = ctx.path
    body = ctx.body or {}
    handle_session_branch_fork(self, path, body)


def patch_path_startswith_api_sessions_and_turns_in_path(
    self: Any, ctx: RouteContext
) -> None:
    path = ctx.path
    body = ctx.body or {}
    handle_session_turn_patch(self, path, body)


def patch_path_startswith_api_sessions_and_branches_in_path(
    self: Any, ctx: RouteContext
) -> None:
    path = ctx.path
    body = ctx.body or {}
    handle_session_branch_patch(self, path, body)


def delete_path_startswith_api_sessions_and_turns_in_path(
    self: Any, ctx: RouteContext
) -> None:
    path = ctx.path
    handle_session_turn_delete(self, path)


def delete_path_startswith_api_sessions_and_branches_in_path(
    self: Any, ctx: RouteContext
) -> None:
    path = ctx.path
    handle_session_branch_delete(self, path)


def _post_route_session_clone(self: Any, ctx: RouteContext) -> None:
    handle_session_clone(self, ctx.path, ctx.body or {})


_ACTIVE_PYTHON_RUNS_LOCK = threading.Lock()
_ACTIVE_PYTHON_RUNS: dict[str, threading.Event] = {}
_MAX_CONCURRENT_PYTHON_RUNS = 4
_MAX_PYTHON_CODE_BYTES = 200_000
_PYTHON_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def _load_interactive_python_runner() -> Any:
    """Lazily imports ``run_interactive_python`` without eager bridge-startup imports."""
    try:
        from research.safe_code_runner import run_interactive_python

        return run_interactive_python
    except ImportError:
        from safe_code_runner import run_interactive_python  # type: ignore[no-redef]

        return run_interactive_python


def _post_route_chat_execute_python(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    if not isinstance(body, dict):
        self._send_json(
            {"success": False, "error": "Invalid JSON request body."},
            status=400,
        )
        return

    code = body.get("code")
    if not isinstance(code, str) or not code.strip():
        self._send_json(
            {"success": False, "error": "Missing or empty 'code' string."},
            status=400,
        )
        return

    if len(code.encode("utf-8")) > _MAX_PYTHON_CODE_BYTES:
        self._send_json(
            {
                "success": False,
                "error": f"Python snippet exceeds {_MAX_PYTHON_CODE_BYTES} byte limit.",
            },
            status=400,
        )
        return

    raw_run_id = body.get("run_id")
    if raw_run_id is None or raw_run_id == "":
        run_id = f"pyrun-{uuid.uuid4().hex[:16]}"
    elif isinstance(raw_run_id, str) and _PYTHON_RUN_ID_RE.match(raw_run_id.strip()):
        run_id = raw_run_id.strip()
    else:
        self._send_json(
            {"success": False, "error": "Invalid 'run_id' format."},
            status=400,
        )
        return

    raw_timeout = body.get("timeout_sec", 60.0)
    try:
        timeout_sec = float(raw_timeout)
        if not math.isfinite(timeout_sec):
            raise ValueError("non-finite timeout")
    except (TypeError, ValueError):
        self._send_json(
            {"success": False, "error": "Invalid 'timeout_sec' value."},
            status=400,
        )
        return
    timeout_sec = max(1.0, min(timeout_sec, 60.0))

    cancel_event = threading.Event()
    with _ACTIVE_PYTHON_RUNS_LOCK:
        if run_id in _ACTIVE_PYTHON_RUNS:
            self._send_json(
                {
                    "success": False,
                    "error": f"Execution run_id '{run_id}' is already active.",
                },
                status=409,
            )
            return
        if len(_ACTIVE_PYTHON_RUNS) >= _MAX_CONCURRENT_PYTHON_RUNS:
            self._send_json(
                {
                    "success": False,
                    "error": "Too many concurrent Python executions. Wait for an active run to finish or stop it first.",
                },
                status=429,
            )
            return
        _ACTIVE_PYTHON_RUNS[run_id] = cancel_event

    try:
        runner = _load_interactive_python_runner()
        outcome = runner(
            code,
            timeout_sec=timeout_sec,
            cancel_event=cancel_event,
        )
    except Exception as exc:
        self._send_json(
            {
                "success": False,
                "run_id": run_id,
                "status": "error",
                "stdout": "",
                "stderr": "",
                "stdout_truncated": False,
                "stderr_truncated": False,
                "result": None,
                "images": [],
                "elapsed_ms": 0,
                "sandbox_engine": "unavailable",
                "error": f"Python runner bridge error: {type(exc).__name__}: {exc}",
                "violations": [],
            },
            status=500,
        )
        return
    finally:
        with _ACTIVE_PYTHON_RUNS_LOCK:
            _ACTIVE_PYTHON_RUNS.pop(run_id, None)

    http_status = 503 if outcome.get("status") == "sandbox_unavailable" else 200
    self._send_json(
        {
            "success": bool(outcome.get("ok")),
            "run_id": run_id,
            **outcome,
        },
        status=http_status,
    )


def _post_route_chat_execute_python_stop(self: Any, ctx: RouteContext) -> None:
    body = ctx.body
    if not isinstance(body, dict):
        self._send_json(
            {"success": False, "error": "Invalid JSON request body."},
            status=400,
        )
        return

    raw_run_id = body.get("run_id")
    if not isinstance(raw_run_id, str) or not _PYTHON_RUN_ID_RE.match(
        raw_run_id.strip()
    ):
        self._send_json(
            {"success": False, "error": "Missing or invalid 'run_id'."},
            status=400,
        )
        return

    run_id = raw_run_id.strip()
    with _ACTIVE_PYTHON_RUNS_LOCK:
        ev = _ACTIVE_PYTHON_RUNS.get(run_id)
        if ev is not None:
            ev.set()
            stopped = True
        else:
            stopped = False

    self._send_json({"success": True, "stopped": stopped, "run_id": run_id})


def register_routes(registry: RouteRegistry) -> None:
    """Register all `chat` routes on the central RouteRegistry."""
    registry.register("GET", "/api/chat/status", get_chat_status, namespace="chat")
    registry.register("GET", "/api/chat/stream", get_chat_stream, namespace="chat")
    registry.register("GET", "/api/chat/jobs", get_chat_jobs, namespace="chat")
    registry.register(
        "GET",
        'path.startswith("/api/chat/attachments/")',
        get_path_startswith_api_chat_attachments,
        namespace="chat",
        matcher=lambda path: path.startswith("/api/chat/attachments/"),
    )
    registry.register("GET", "/api/sessions", get_sessions, namespace="chat")
    registry.register(
        "GET",
        'path.startswith("/api/sessions/") and path.endswith("/dag")',
        get_path_startswith_api_sessions_and_path_endswith_dag,
        namespace="chat",
        matcher=lambda path: (
            path.startswith("/api/sessions/") and path.endswith("/dag")
        ),
    )
    registry.register("POST", "/api/chat", post_chat, namespace="chat")
    registry.register("POST", "/api/chat/submit", post_chat_submit, namespace="chat")
    registry.register(
        "POST", "/api/chat/compare/merge", post_chat_compare_merge, namespace="chat"
    )
    registry.register(
        "POST", "/api/chat/followups", post_chat_followups, namespace="chat"
    )
    registry.register(
        "POST",
        "/api/chat/sessions/promote",
        post_chat_sessions_promote,
        namespace="chat",
    )
    registry.register(
        "POST",
        "/api/chat/sessions/ephemeral/close",
        post_chat_sessions_ephemeral_close,
        namespace="chat",
    )
    registry.register("POST", "/api/chat/title", post_chat_title, namespace="chat")
    registry.register_paths(
        "POST", ("/api/chat/abort", "/api/chat/stop"), post_chat_abort, namespace="chat"
    )
    registry.register(
        "POST",
        "/api/chat/parse_file",
        post_chat_parse_file,
        namespace="chat",
        max_body_bytes=lambda: _MAX_PARSE_FILE_BODY,
    )
    registry.register(
        "POST", "/api/chat/attach_url", post_chat_attach_url, namespace="chat"
    )
    registry.register(
        "POST",
        "/api/chat/attachments/delete",
        post_chat_attachments_delete,
        namespace="chat",
    )
    registry.register(
        "POST",
        "/api/chat/execute-python",
        _post_route_chat_execute_python,
        namespace="chat",
    )
    registry.register(
        "POST",
        "/api/chat/execute-python/stop",
        _post_route_chat_execute_python_stop,
        namespace="chat",
    )
    registry.register(
        "POST",
        "/api/sessions/import",
        post_sessions_import,
        namespace="chat",
        max_body_bytes=60000000,
    )
    registry.register(
        "POST", "/api/sessions/archive-all", post_sessions_archive_all, namespace="chat"
    )
    registry.register(
        "POST",
        "/api/sessions/unarchive-all",
        post_sessions_unarchive_all,
        namespace="chat",
    )
    registry.register(
        "POST",
        'path.startswith("/api/sessions/") and path.endswith("/archive")',
        post_path_startswith_api_sessions_and_path_endswith_archive,
        namespace="chat",
        matcher=lambda path: (
            path.startswith("/api/sessions/") and path.endswith("/archive")
        ),
    )
    registry.register(
        "POST",
        'path.startswith("/api/sessions/") and path.endswith("/clone")',
        _post_route_session_clone,
        namespace="chat",
        matcher=lambda path: (
            path.startswith("/api/sessions/") and path.endswith("/clone")
        ),
    )
    registry.register(
        "POST",
        'path.startswith("/api/sessions/") and path.endswith("/branches/switch")',
        post_path_startswith_api_sessions_and_path_endswith_branches_switch,
        namespace="chat",
        matcher=lambda path: (
            path.startswith("/api/sessions/") and path.endswith("/branches/switch")
        ),
    )
    registry.register(
        "POST",
        'path.startswith("/api/sessions/") and path.endswith("/branches/fork")',
        post_path_startswith_api_sessions_and_path_endswith_branches_fork,
        namespace="chat",
        matcher=lambda path: (
            path.startswith("/api/sessions/") and path.endswith("/branches/fork")
        ),
    )
    registry.register(
        "PATCH",
        'path.startswith("/api/sessions/") and "/turns/" in path',
        patch_path_startswith_api_sessions_and_turns_in_path,
        namespace="chat",
        matcher=lambda path: path.startswith("/api/sessions/") and "/turns/" in path,
    )
    registry.register(
        "PATCH",
        'path.startswith("/api/sessions/") and "/branches/" in path',
        patch_path_startswith_api_sessions_and_branches_in_path,
        namespace="chat",
        matcher=lambda path: path.startswith("/api/sessions/") and "/branches/" in path,
    )
    registry.register(
        "DELETE",
        'path.startswith("/api/sessions/") and "/turns/" in path',
        delete_path_startswith_api_sessions_and_turns_in_path,
        namespace="chat",
        matcher=lambda path: path.startswith("/api/sessions/") and "/turns/" in path,
    )
    registry.register(
        "DELETE",
        'path.startswith("/api/sessions/") and "/branches/" in path',
        delete_path_startswith_api_sessions_and_branches_in_path,
        namespace="chat",
        matcher=lambda path: path.startswith("/api/sessions/") and "/branches/" in path,
    )
