"""Safe OpenUI Query() and Mutation() Tool Dispatcher for HUGUR Studio.

Executes allow-listed read-only workstation diagnostic queries and MCP Hub tools
for OpenUI components (`Query()` / `Mutation()`), enforcing:
  - Strict allow-list for zero-prompt read-only queries (`Risk.READ`).
  - Explicit HITL confirmation (`confirm=True`) for any mutating or non-read-only tool.
  - Output scrubbing via `ingest.scan_secret_content` and `ingest.defang_envelope_markers`.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    from research import hardware_deep_probe, ingest, pc_diagnostics
except ImportError:
    import hardware_deep_probe
    import ingest
    import pc_diagnostics


READONLY_BUILTIN_TOOLS: Dict[str, Callable[[Dict[str, Any]], Any]] = {
    "hugur_disk_report": lambda _args: pc_diagnostics.get_disk_storage_report(),
    "hugur_battery_report": lambda _args: pc_diagnostics.get_battery_power_report(),
    "hugur_processes_report": lambda args: pc_diagnostics.get_top_processes_report(
        limit=max(1, min(25, int((args or {}).get("limit", 10) or 10)))
    ),
    "hugur_wifi_report": lambda _args: pc_diagnostics.get_wifi_full_report(),
    "hugur_network_adapters_report": lambda _args: (
        pc_diagnostics.get_network_interfaces_report()
    ),
    "hugur_hardware_snapshot": lambda _args: (
        hardware_deep_probe.get_deep_hardware_snapshot()
    ),
}


def list_readonly_openui_tool_names() -> List[str]:
    """Return read-only OpenUI workstation Query() tool names."""
    return sorted(READONLY_BUILTIN_TOOLS.keys())


def _scrub_payload(val: Any, depth: int = 0) -> Any:
    """Recursively scrub secrets and untrusted envelope markers from tool output."""
    if depth > 8:
        return "[truncated]"
    if isinstance(val, str):
        hit = ingest.scan_secret_content(val, file_path="openui_tool_output")
        if hit is not None:
            return "[REDACTED: potential credential detected]"
        return ingest.defang_envelope_markers(val)
    if isinstance(val, list):
        return [_scrub_payload(item, depth + 1) for item in val[:200]]
    if isinstance(val, dict):
        return {
            str(k): _scrub_payload(v, depth + 1) for k, v in list(val.items())[:100]
        }
    return val


def execute_openui_tool(
    tool_name: str,
    arguments: Optional[Dict[str, Any]] = None,
    *,
    confirm: bool = False,
    mcp_hub: Any = None,
) -> Tuple[int, Dict[str, Any]]:
    """Execute an OpenUI Query()/Mutation() tool call safely.

    Returns (http_status, response_dict).
    """
    name = str(tool_name or "").strip()
    args = arguments if isinstance(arguments, dict) else {}
    if not name:
        return 400, {"success": False, "error": "Tool name is required."}

    # 1. Built-in read-only workstation diagnostic tools
    if name in READONLY_BUILTIN_TOOLS:
        try:
            raw_res = READONLY_BUILTIN_TOOLS[name](args)
            return 200, {
                "success": True,
                "tool": name,
                "result": _scrub_payload(raw_res),
            }
        except Exception as exc:
            return 500, {
                "success": False,
                "tool": name,
                "error": f"Tool execution error: {exc}",
            }

    # 2. MCP Hub tool routing (format: "mcp:<server>:<tool>" or direct MCP lookup)
    if mcp_hub is not None and name.startswith("mcp:"):
        parts = name.split(":", 2)
        if len(parts) != 3 or not parts[1] or not parts[2]:
            return 400, {
                "success": False,
                "error": f"Invalid MCP OpenUI tool identifier '{name}'.",
            }
        srv_name, mcp_tool = parts[1].strip(), parts[2].strip()
        try:
            is_readonly = False
            if hasattr(mcp_hub, "is_tool_readonly"):
                is_readonly = bool(mcp_hub.is_tool_readonly(srv_name, mcp_tool))
            if not is_readonly and not confirm:
                return 403, {
                    "success": False,
                    "hitl_required": True,
                    "tool": name,
                    "server": srv_name,
                    "mcp_tool": mcp_tool,
                    "reason": "Mutating or unverified MCP tool requires explicit user confirmation (confirm: true).",
                }
            res = mcp_hub.call_tool(srv_name, mcp_tool, args, confirm=bool(confirm))
            return 200, {"success": True, "tool": name, "result": _scrub_payload(res)}
        except PermissionError as exc:
            return 403, {
                "success": False,
                "hitl_required": True,
                "tool": name,
                "reason": str(exc),
                "error": str(exc),
            }
        except Exception as exc:
            return 500, {"success": False, "tool": name, "error": str(exc)}

    # 3. Unknown or unapproved mutation tool -> fail closed
    if not confirm:
        return 403, {
            "success": False,
            "hitl_required": False,
            "tool": name,
            "error": f"Unknown or disallowed OpenUI tool '{name}'.",
        }
    return 403, {
        "success": False,
        "hitl_required": False,
        "tool": name,
        "error": f"OpenUI tool '{name}' is not registered in HUGUR's allowlist.",
    }
