"""Shared pure-stdlib JSON-RPC 2.0 dispatch and STDIO loop helpers for PAI MCP servers."""

from __future__ import annotations

import json
import sys
from typing import Any, Callable, Dict, Iterable, List, Optional, TextIO

DEFAULT_MCP_PROTOCOL_VERSION = "2024-11-05"


def dispatch_jsonrpc_request(
    req: Dict[str, Any],
    *,
    server_info: Dict[str, str],
    tools: List[Dict[str, Any]],
    call_tool: Callable[[str, Dict[str, Any]], Dict[str, Any]],
    protocol_version: str = DEFAULT_MCP_PROTOCOL_VERSION,
) -> Optional[Dict[str, Any]]:
    """Dispatches a single MCP JSON-RPC 2.0 request object.

    Handles `notifications/initialized`, `initialize`, `tools/list`, `tools/call`,
    and `-32601` unknown-method responses. Returns `None` for notifications so
    callers emit no response line.
    """
    req_id = req.get("id")
    method = str(req.get("method", ""))
    params = req.get("params") or {}

    if method == "notifications/initialized":
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": protocol_version,
                "serverInfo": server_info,
                "capabilities": {"tools": {}},
            },
        }

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": tools},
        }

    if method == "tools/call":
        tool_name = str(params.get("name", ""))
        tool_args = params.get("arguments") or {}
        result = call_tool(tool_name, tool_args)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": result,
        }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def run_jsonrpc_stdio_loop(
    handle_request: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]],
    *,
    stdin: Optional[Iterable[str]] = None,
    stdout: Optional[TextIO] = None,
    include_parse_error_detail: bool = False,
) -> int:
    """Runs a newline-delimited JSON-RPC 2.0 request/response loop over STDIO."""
    in_stream = sys.stdin if stdin is None else stdin
    out_stream = sys.stdout if stdout is None else stdout

    for line in in_stream:
        raw = line.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except json.JSONDecodeError as exc:
            error_msg = f"Parse error: {exc}" if include_parse_error_detail else "Parse error"
            resp: Optional[Dict[str, Any]] = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": error_msg},
            }
            out_stream.write(json.dumps(resp) + "\n")
            out_stream.flush()
            continue

        resp = handle_request(req)
        if resp is not None:
            out_stream.write(json.dumps(resp) + "\n")
            out_stream.flush()

    return 0
