"""Shared pure-stdlib JSON-RPC 2.0 dispatch and STDIO loop helpers for PAI MCP servers."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterable
from typing import Any, TextIO

DEFAULT_MCP_PROTOCOL_VERSION = "2024-11-05"


def dispatch_jsonrpc_request(
    req: dict[str, Any],
    *,
    server_info: dict[str, str],
    tools: list[dict[str, Any]],
    call_tool: Callable[[str, dict[str, Any]], dict[str, Any]],
    protocol_version: str = DEFAULT_MCP_PROTOCOL_VERSION,
) -> dict[str, Any] | None:
    """Dispatches a single MCP JSON-RPC 2.0 request object.

    Handles `notifications/initialized`, `initialize`, `tools/list`, `tools/call`,
    and `-32601` unknown-method responses. Returns `None` for notifications so
    callers emit no response line.
    """
    if not isinstance(req, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request"},
        }

    req_id = req.get("id")
    method = str(req.get("method", ""))
    raw_params = req.get("params")
    params = raw_params if isinstance(raw_params, dict) else {}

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
        raw_args = params.get("arguments")
        tool_args = raw_args if isinstance(raw_args, dict) else {}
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
    handle_request: Callable[[dict[str, Any]], dict[str, Any] | None],
    *,
    stdin: Iterable[str] | None = None,
    stdout: TextIO | None = None,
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
            error_msg = (
                f"Parse error: {exc}" if include_parse_error_detail else "Parse error"
            )
            resp: dict[str, Any] | None = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": error_msg},
            }
            out_stream.write(json.dumps(resp) + "\n")
            out_stream.flush()
            continue

        if not isinstance(req, dict):
            resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request"},
            }
            out_stream.write(json.dumps(resp) + "\n")
            out_stream.flush()
            continue

        resp = handle_request(req)
        if resp is not None:
            out_stream.write(json.dumps(resp) + "\n")
            out_stream.flush()

    return 0
