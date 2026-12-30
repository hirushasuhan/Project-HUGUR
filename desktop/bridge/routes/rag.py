# ruff: noqa: E402, F841
"""Bridge HTTP route handlers for the `rag` domain namespace."""

from __future__ import annotations

import base64
import os
import sys
from typing import Any

sys.dont_write_bytecode = True

from ..auth import _get_workspace_graph_bridge, _WorkspaceAccessError
from ..chat_pipeline import _is_ephemeral_request
from ..lazy import (
    _local_rag_store,
    _safe_asdict,
    fetch_live_weather,
    format_factcheck_report,
    is_internet_enabled,
    search_web,
    verify_text_claims,
)
from ..models_service import (
    _compute_local_rag_embeddings,
    get_local_rag_embedding_status,
    get_rag_char_budget,
    get_rag_settings,
    save_rag_settings,
    validate_rag_settings,
)
from ..router import RouteContext, RouteRegistry
from ..system_service import parse_uploaded_file_content


def _get_route_14(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    proj_q = query_params.get("project_path", [""])[0].strip()
    try:
        gb = _get_workspace_graph_bridge(proj_q)
    except _WorkspaceAccessError as ws_exc:
        self._send_json(
            {"success": False, "error": ws_exc.message},
            status=ws_exc.status_code,
        )
        return
    if gb is None:
        self._send_json(
            {
                "success": False,
                "error": "Invalid or unavailable workspace path.",
            },
            status=400,
        )
    else:
        rep = gb.ensure_index(incremental=True)
        self._send_json(
            {
                "success": True,
                "report": _safe_asdict(rep),
                "god_nodes": gb.god_nodes(limit=10),
                "cycles": gb.find_import_cycles(limit=6),
                "overview": gb.architecture_overview(token_budget=1200),
            }
        )


def _get_route_19(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    city = query_params.get("city", [""])[0]
    ok, msg, raw = fetch_live_weather(city)
    self._send_json({"success": ok, "message": msg, "data": raw})


def _get_route_20(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    q = query_params.get("q", [""])[0]
    ok, msg, res = search_web(q)
    self._send_json({"success": ok, "message": msg, "results": res})


def _get_route_86(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._send_json(
        {
            "success": True,
            "collections": _local_rag_store.list_collections(),
            "embedding_status": get_local_rag_embedding_status(),
            "char_budget": get_rag_char_budget(),
        }
    )


def _get_route_87(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._send_json(
        {
            "success": True,
            "embedding_status": get_local_rag_embedding_status(),
            "char_budget": get_rag_char_budget(),
            "db_path": str(_local_rag_store.db_path),
        }
    )


def _post_route_140(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    try:
        gb = _get_workspace_graph_bridge(str(body.get("project_path") or ""))
    except _WorkspaceAccessError as ws_exc:
        self._send_json(
            {"success": False, "error": ws_exc.message},
            status=ws_exc.status_code,
        )
        return
    if gb is None:
        self._send_json(
            {
                "success": False,
                "error": "Invalid workspace path for Graphify query.",
            },
            status=400,
        )
    else:
        gb.ensure_index(incremental=True)
        pack = gb.query_context(
            str(body.get("question") or ""),
            mode=str(body.get("mode") or "bfs"),
            depth=int(body.get("depth") or 2),
            token_budget=int(body.get("token_budget") or 1800),
            seeds=body.get("seeds") if isinstance(body.get("seeds"), list) else None,
        )
        self._send_json({"success": True, "pack": _safe_asdict(pack)})


def _post_route_141(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    try:
        gb = _get_workspace_graph_bridge(str(body.get("project_path") or ""))
    except _WorkspaceAccessError as ws_exc:
        self._send_json(
            {"success": False, "error": ws_exc.message},
            status=ws_exc.status_code,
        )
        return
    if gb is None:
        self._send_json(
            {"success": False, "error": "Invalid workspace path."}, status=400
        )
    else:
        gb.ensure_index(incremental=True)
        aff = gb.affected(
            [str(f) for f in (body.get("changed_files") or [])],
            hops=int(body.get("hops") or 2),
        )
        self._send_json({"success": True, "affected": _safe_asdict(aff)})


def _post_route_142(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    try:
        gb = _get_workspace_graph_bridge(str(body.get("project_path") or ""))
    except _WorkspaceAccessError as ws_exc:
        self._send_json(
            {"success": False, "error": ws_exc.message},
            status=ws_exc.status_code,
        )
        return
    if gb is None:
        self._send_json(
            {"success": False, "error": "Invalid workspace path."}, status=400
        )
    else:
        try:
            rec = gb.reflector.record_outcome(
                outcome=str(body.get("outcome") or "useful"),
                note=str(body.get("note") or ""),
                code_node_ids=body.get("code_node_ids") or [],
                community_ids=body.get("community_ids") or [],
                author_role=str(body.get("author_role") or "user"),
            )
            gb.reflector.sync_to_para_store()
            self._send_json({"success": True, "record": _safe_asdict(rec)})
        except Exception as exc:
            self._send_json({"success": False, "error": str(exc)}, status=400)


def _post_route_145(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    if not is_internet_enabled():
        self._send_json(
            {
                "success": False,
                "error": "Live fact-checking requires internet access, which is currently disabled in settings.",
                "claims": [],
                "report": "",
            }
        )
        return
    text = body.get("text", "")
    claims = verify_text_claims(text)
    claims_data = [
        {
            "statement": c.statement,
            "verdict": c.verdict,
            "confidence": c.confidence,
            "citations": c.citations,
            "notes": c.notes,
        }
        for c in claims
    ]
    report = format_factcheck_report(claims)
    self._send_json({"success": True, "claims": claims_data, "report": report})


def _post_route_225(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    col_name = str(body.get("name") or "").strip()
    col_desc = str(body.get("description") or "").strip()
    try:
        created = _local_rag_store.create_collection(
            name=col_name, description=col_desc
        )
        self._send_json({"success": True, "collection": created}, status=201)
    except ValueError as exc:
        self._send_json({"success": False, "error": str(exc)}, status=400)


def _post_route_229(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    col_id = str(body.get("collection_id") or body.get("id") or "").strip()
    if not col_id:
        self._send_json(
            {"success": False, "error": "collection_id is required."},
            status=400,
        )
    else:
        ok_del = _local_rag_store.delete_collection(col_id)
        self._send_json(
            {
                "success": ok_del,
                "error": None if ok_del else f"Collection not found: {col_id}",
            },
            status=200 if ok_del else 404,
        )


def _post_route_230(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body if isinstance(ctx.body, dict) else {}

    col_id = str(body.get("collection_id") or "").strip()
    fname = str(body.get("name") or body.get("filename") or "document.txt").strip()
    if not col_id:
        self._send_json(
            {"success": False, "error": "collection_id is required."},
            status=400,
        )
        return
    ext_check = os.path.splitext(fname)[1].lower().lstrip(".")
    if ext_check in ("png", "jpg", "jpeg", "webp", "gif", "bmp"):
        self._send_json(
            {
                "success": False,
                "error": "Images are handled via multimodal chat attachments and are not indexed in document RAG collections.",
            },
            status=400,
        )
        return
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
        raw_bytes = str(body.get("content") or "").encode("utf-8")

    parsed = parse_uploaded_file_content(fname, raw_bytes, max_chars=None)
    if not parsed.get("success"):
        self._send_json(parsed, status=400)
        return
    try:
        rag_sid = str(body.get("session_id") or "").strip()
        rag_cfg = get_rag_settings()
        chunk_override: dict[str, Any] = {}
        if "chunk_size" in body and body.get("chunk_size") is not None:
            chunk_override["chunk_size"] = body.get("chunk_size")
        if "chunk_overlap" in body and body.get("chunk_overlap") is not None:
            chunk_override["chunk_overlap"] = body.get("chunk_overlap")
        if chunk_override:
            rag_cfg_validated, cfg_err = validate_rag_settings(
                chunk_override, current=rag_cfg
            )
            if cfg_err is not None or rag_cfg_validated is None:
                self._send_json(
                    {"success": False, "error": cfg_err or "Invalid chunk settings."},
                    status=400,
                )
                return
            rag_cfg = rag_cfg_validated
        doc_meta = _local_rag_store.index_document(
            filename=parsed.get("filename") or fname,
            text=parsed.get("content") or "",
            file_type=parsed.get("type") or "txt",
            collection_id=col_id,
            session_id=rag_sid,
            embed_fn=_compute_local_rag_embeddings,
            chunk_size=rag_cfg["chunk_size"],
            chunk_overlap=rag_cfg["chunk_overlap"],
            ephemeral=_is_ephemeral_request(body),
        )
        self._send_json(
            {
                "success": True,
                "document": doc_meta,
                "embedding_status": get_local_rag_embedding_status(),
            },
            status=201,
        )
    except (ValueError, PermissionError) as exc:
        self._send_json({"success": False, "error": str(exc)}, status=400)


def _post_route_231(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    doc_id = str(body.get("doc_id") or body.get("id") or "").strip()
    if not doc_id:
        self._send_json({"success": False, "error": "doc_id is required."}, status=400)
    else:
        ok_del = _local_rag_store.delete_document(doc_id)
        self._send_json(
            {
                "success": ok_del,
                "error": None if ok_del else f"Document not found: {doc_id}",
            },
            status=200 if ok_del else 404,
        )


def _delete_route_238(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    col_id = (query_params.get("id", [""])[0] or "").strip()
    if not col_id:
        self._send_json(
            {"success": False, "error": "Collection id is required."},
            status=400,
        )
    else:
        ok_del = _local_rag_store.delete_collection(col_id)
        self._send_json(
            {
                "success": ok_del,
                "error": None if ok_del else f"Collection not found: {col_id}",
            },
            status=200 if ok_del else 404,
        )


def _get_rag_settings(self: Any, ctx: RouteContext) -> None:
    self._send_json(
        {
            "success": True,
            "settings": get_rag_settings(),
            "embedding_status": get_local_rag_embedding_status(),
        }
    )


def _post_rag_settings(self: Any, ctx: RouteContext) -> None:
    body = ctx.body if isinstance(ctx.body, dict) else {}
    saved, err = save_rag_settings(body)
    if err is not None or saved is None:
        self._send_json(
            {"success": False, "error": err or "Invalid RAG settings."}, status=400
        )
        return
    self._send_json({"success": True, "settings": saved})


def _post_rag_reindex(self: Any, ctx: RouteContext) -> None:
    body = ctx.body if isinstance(ctx.body, dict) else {}
    rag_cfg = get_rag_settings()
    col_id = str(body.get("collection_id") or "").strip() or None
    chunk_override: dict[str, Any] = {}
    if "chunk_size" in body and body.get("chunk_size") is not None:
        chunk_override["chunk_size"] = body.get("chunk_size")
    if "chunk_overlap" in body and body.get("chunk_overlap") is not None:
        chunk_override["chunk_overlap"] = body.get("chunk_overlap")
    if chunk_override:
        validated, err = validate_rag_settings(chunk_override, current=rag_cfg)
        if err is not None or validated is None:
            self._send_json(
                {"success": False, "error": err or "Invalid chunk settings."},
                status=400,
            )
            return
        rag_cfg = validated
    try:
        summary = _local_rag_store.reindex(
            embed_fn=_compute_local_rag_embeddings,
            chunk_size=rag_cfg["chunk_size"],
            chunk_overlap=rag_cfg["chunk_overlap"],
            collection_id=col_id,
        )
        self._send_json(
            {
                "success": True,
                **summary,
                "settings": rag_cfg,
                "embedding_status": get_local_rag_embedding_status(),
            }
        )
    except ValueError as exc:
        self._send_json({"success": False, "error": str(exc)}, status=400)


def register_routes(registry: RouteRegistry) -> None:
    """Register all `rag` routes on the central RouteRegistry."""
    registry.register("GET", "/api/graph/overview", _get_route_14, namespace="rag")
    registry.register("GET", "/api/weather", _get_route_19, namespace="rag")
    registry.register("GET", "/api/search", _get_route_20, namespace="rag")
    registry.register("GET", "/api/rag/collections", _get_route_86, namespace="rag")
    registry.register("GET", "/api/rag/status", _get_route_87, namespace="rag")
    registry.register("GET", "/api/rag/settings", _get_rag_settings, namespace="rag")
    registry.register("POST", "/api/graph/query", _post_route_140, namespace="rag")
    registry.register("POST", "/api/graph/affected", _post_route_141, namespace="rag")
    registry.register("POST", "/api/graph/reflect", _post_route_142, namespace="rag")
    registry.register("POST", "/api/factcheck", _post_route_145, namespace="rag")
    registry.register("POST", "/api/rag/collections", _post_route_225, namespace="rag")
    registry.register(
        "POST", "/api/rag/collections/delete", _post_route_229, namespace="rag"
    )
    registry.register(
        "POST", "/api/rag/collections/upload", _post_route_230, namespace="rag"
    )
    registry.register(
        "POST", "/api/rag/documents/delete", _post_route_231, namespace="rag"
    )
    registry.register("POST", "/api/rag/settings", _post_rag_settings, namespace="rag")
    registry.register("POST", "/api/rag/reindex", _post_rag_reindex, namespace="rag")
    registry.register(
        "DELETE", "/api/rag/collections", _delete_route_238, namespace="rag"
    )
