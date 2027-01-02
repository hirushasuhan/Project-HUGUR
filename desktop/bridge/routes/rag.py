# ruff: noqa: E402
"""Bridge HTTP route handlers for the `rag` domain namespace."""

from __future__ import annotations

import base64
import os
import sys
from typing import Any

sys.dont_write_bytecode = True

from ..auth import _get_workspace_graph_bridge, _WorkspaceAccessError
from ..chat_pipeline import _is_ephemeral_request
from ..contracts import GraphAffectedRequest, GraphQueryRequest, validate_payload
from ..lazy import (
    _local_rag_store,
    _safe_asdict,
    fetch_live_weather,
    format_factcheck_report,
    get_public_search_config,
    is_internet_enabled,
    list_search_providers,
    save_web_search_config,
    search_web,
    test_search_provider,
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


def get_graph_overview(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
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


def get_weather(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    city = query_params.get("city", [""])[0]
    ok, msg, raw = fetch_live_weather(city)
    self._send_json({"success": ok, "message": msg, "data": raw})


def get_search(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
    q = query_params.get("q", [""])[0]
    raw_max = (query_params.get("max_results", [""])[0] or "").strip()
    max_results: int | None = None
    if raw_max:
        try:
            parsed_max = int(raw_max)
        except ValueError:
            self._send_json(
                {
                    "success": False,
                    "error": "'max_results' must be an integer between 1 and 20.",
                    "results": [],
                },
                status=400,
            )
            return
        max_results = max(1, min(20, parsed_max))
    if max_results is None:
        ok, msg, res = search_web(q)
    else:
        ok, msg, res = search_web(q, max_results=max_results)
    pub_cfg = get_public_search_config()
    self._send_json(
        {
            "success": ok,
            "message": msg,
            "results": res,
            "provider": pub_cfg.get("provider", "duckduckgo"),
        }
    )


def _get_search_config(self: Any, ctx: RouteContext) -> None:
    pub_cfg = get_public_search_config()
    self._send_json(
        {
            "success": True,
            "config": pub_cfg,
            "providers": list_search_providers(),
            "internet_enabled": bool(is_internet_enabled()),
        }
    )


def _post_search_config(self: Any, ctx: RouteContext) -> None:
    body = ctx.body if isinstance(ctx.body, dict) else {}
    api_key = body.get("api_key")
    clear_api_key = bool(body.get("clear_api_key", False))
    settings_payload = {
        k: v for k, v in body.items() if k not in ("api_key", "clear_api_key")
    }
    ok, msg, pub_cfg = save_web_search_config(
        settings_payload,
        api_key=str(api_key) if api_key is not None else None,
        clear_api_key=clear_api_key,
    )
    if not ok:
        self._send_json({"success": False, "error": msg}, status=400)
        return
    self._send_json({"success": True, "message": msg, "config": pub_cfg})


def _post_search_test(self: Any, ctx: RouteContext) -> None:
    body = ctx.body if isinstance(ctx.body, dict) else {}
    if not is_internet_enabled():
        self._send_json(
            {
                "success": False,
                "error": "Internet access is disabled in HUGUR settings (offline air-gap mode).",
                "latency_ms": 0,
                "result_count": 0,
                "sample_results": [],
            }
        )
        return
    api_key = body.get("api_key")
    test_query = str(body.get("query") or "python documentation").strip()
    settings_payload = {k: v for k, v in body.items() if k not in ("api_key", "query")}
    result = test_search_provider(
        settings_payload,
        api_key=str(api_key) if api_key is not None else None,
        query=test_query,
    )
    self._send_json(result)


def get_rag_collections(self: Any, ctx: RouteContext) -> None:
    self._send_json(
        {
            "success": True,
            "collections": _local_rag_store.list_collections(),
            "embedding_status": get_local_rag_embedding_status(),
            "char_budget": get_rag_char_budget(),
        }
    )


def get_rag_status(self: Any, ctx: RouteContext) -> None:
    self._send_json(
        {
            "success": True,
            "embedding_status": get_local_rag_embedding_status(),
            "char_budget": get_rag_char_budget(),
            "db_path": str(_local_rag_store.db_path),
        }
    )


def post_graph_query(self: Any, ctx: RouteContext) -> None:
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
        validated = getattr(ctx, "validated_body", None)
        req = (
            validated
            if isinstance(validated, GraphQueryRequest)
            else validate_payload(GraphQueryRequest, body or {})
        )
        gb.ensure_index(incremental=True)
        pack = gb.query_context(
            req.question,
            mode=req.mode,
            depth=req.depth,
            token_budget=req.token_budget,
            seeds=req.seeds,
        )
        self._send_json({"success": True, "pack": _safe_asdict(pack)})


def post_graph_affected(self: Any, ctx: RouteContext) -> None:
    validated = getattr(ctx, "validated_body", None)
    req = (
        validated
        if isinstance(validated, GraphAffectedRequest)
        else validate_payload(GraphAffectedRequest, ctx.body or {})
    )
    try:
        gb = _get_workspace_graph_bridge(req.project_path)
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
            [str(f) for f in req.changed_files],
            hops=req.hops,
        )
        self._send_json({"success": True, "affected": _safe_asdict(aff)})


def post_graph_reflect(self: Any, ctx: RouteContext) -> None:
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


def post_factcheck(self: Any, ctx: RouteContext) -> None:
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


def post_rag_collections(self: Any, ctx: RouteContext) -> None:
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


def _post_route_rag_rename_collection(self: Any, ctx: RouteContext) -> None:
    body = ctx.body or {}
    col_id = str(body.get("collection_id") or body.get("id") or "").strip()
    col_name = str(body.get("name") or "")
    if not col_id:
        self._send_json(
            {"success": False, "error": "collection_id is required."},
            status=400,
        )
        return
    try:
        renamed = _local_rag_store.rename_collection(
            collection_id=col_id, name=col_name
        )
        self._send_json({"success": True, "collection": renamed}, status=200)
    except ValueError as exc:
        status = 404 if "not found" in str(exc).lower() else 400
        self._send_json({"success": False, "error": str(exc)}, status=status)


def post_rag_collections_delete(self: Any, ctx: RouteContext) -> None:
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


def post_rag_collections_upload(self: Any, ctx: RouteContext) -> None:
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


def post_rag_documents_delete(self: Any, ctx: RouteContext) -> None:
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


def delete_rag_collections(self: Any, ctx: RouteContext) -> None:
    query_params = ctx.query_params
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
    registry.register("GET", "/api/graph/overview", get_graph_overview, namespace="rag")
    registry.register("GET", "/api/weather", get_weather, namespace="rag")
    registry.register("GET", "/api/search", get_search, namespace="rag")
    registry.register("GET", "/api/search/config", _get_search_config, namespace="rag")
    registry.register(
        "POST", "/api/search/config", _post_search_config, namespace="rag"
    )
    registry.register("POST", "/api/search/test", _post_search_test, namespace="rag")
    registry.register(
        "GET", "/api/rag/collections", get_rag_collections, namespace="rag"
    )
    registry.register("GET", "/api/rag/status", get_rag_status, namespace="rag")
    registry.register("GET", "/api/rag/settings", _get_rag_settings, namespace="rag")
    registry.register(
        "POST",
        "/api/graph/query",
        post_graph_query,
        namespace="rag",
        request_schema=GraphQueryRequest,
    )
    registry.register(
        "POST",
        "/api/graph/affected",
        post_graph_affected,
        namespace="rag",
        request_schema=GraphAffectedRequest,
    )
    registry.register("POST", "/api/graph/reflect", post_graph_reflect, namespace="rag")
    registry.register("POST", "/api/factcheck", post_factcheck, namespace="rag")
    registry.register(
        "POST", "/api/rag/collections", post_rag_collections, namespace="rag"
    )
    registry.register(
        "POST",
        "/api/rag/collections/rename",
        _post_route_rag_rename_collection,
        namespace="rag",
    )
    registry.register(
        "POST",
        "/api/rag/collections/delete",
        post_rag_collections_delete,
        namespace="rag",
    )
    registry.register(
        "POST",
        "/api/rag/collections/upload",
        post_rag_collections_upload,
        namespace="rag",
    )
    registry.register(
        "POST", "/api/rag/documents/delete", post_rag_documents_delete, namespace="rag"
    )
    registry.register("POST", "/api/rag/settings", _post_rag_settings, namespace="rag")
    registry.register("POST", "/api/rag/reindex", _post_rag_reindex, namespace="rag")
    registry.register(
        "DELETE", "/api/rag/collections", delete_rag_collections, namespace="rag"
    )
