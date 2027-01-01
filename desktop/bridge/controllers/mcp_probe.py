# ruff: noqa: E402
"""MCP server configuration probe HTTP controller helpers."""

from __future__ import annotations

import json
import sys
from typing import Any

sys.dont_write_bytecode = True

from ..lazy import (
    _mcp_hub_mod,
    mcp_client,
)
from ..presets import _mcp_hub
from ..prompts import get_mcp_config_path, load_mcp_servers


def _probe_mcp_json_payload(
    handler: Any, raw_mcp_json: Any, raw_mcp_servers: Any
) -> None:
    """Probe one or more MCP server definitions from raw mcp_json/mcpServers payload."""
    payload = (
        raw_mcp_json if raw_mcp_json is not None else {"mcpServers": raw_mcp_servers}
    )
    try:
        parsed = _mcp_hub_mod.parse_mcp_json_config(payload, allow_unpinned=True)
    except Exception as exc:
        handler._send_json({"success": False, "error": str(exc)}, status=400)
        return
    if len(parsed) > 10:
        handler._send_json(
            {
                "success": False,
                "error": "Probe supports at most 10 servers per request.",
            },
            status=400,
        )
        return
    probe_targets: list[tuple[dict[str, Any], dict[str, str]]] = []
    results: list[dict[str, Any]] = []
    for item in parsed:
        item_trans = str(item.get("transport") or "stdio").strip().lower()
        item_cmd = str(item.get("command") or "").strip()
        if item_trans in ("http", "sse", "streamable_http", "streamable-http"):
            try:
                mcp_client.validate_mcp_loopback_port(item_cmd)
            except Exception as exc:
                handler._send_json(
                    {"success": False, "error": f"Invalid MCP endpoint URL: {exc}"},
                    status=403,
                )
                return
        if not item.get("valid"):
            results.append(
                {
                    "name": item.get("name", ""),
                    "transport": item.get("transport", "stdio"),
                    "ok": False,
                    "tools_count": 0,
                    "tools": [],
                    "error": item.get("error", "Invalid server configuration"),
                }
            )
            continue
        if item_trans in ("http", "sse", "streamable_http", "streamable-http"):
            is_loopback = mcp_client._is_loopback_http_url(item_cmd)
            try:
                mcp_client.validate_mcp_http_url(item_cmd, allow_private=is_loopback)
            except Exception as exc:
                handler._send_json(
                    {"success": False, "error": f"Invalid MCP endpoint URL: {exc}"},
                    status=400,
                )
                return
        overrides: dict[str, str] = {}
        for sk, sv in (item.get("secret_env") or {}).items():
            overrides[sk] = sv
        for hk, hv in (item.get("secret_headers") or {}).items():
            overrides[f"header:{hk}"] = hv
        probe_targets.append((item, overrides))
    saved_for_probe = load_mcp_servers() if get_mcp_config_path().is_file() else []
    for cfg, _overrides in probe_targets:
        try:
            _mcp_hub.validate_server_vault_scopes(
                cfg,
                saved_servers=saved_for_probe,
                allow_bind_unscoped=False,
                allow_unscoped=False,
            )
        except PermissionError as exc:
            handler._send_json({"success": False, "error": str(exc)}, status=403)
            return
    if probe_targets:
        try:
            probed = _mcp_hub.probe_server_configs(
                probe_targets,
                confirm_fn=lambda _req: True,
                allow_unpinned=True,
                timeout_sec=15.0,
            )
        except PermissionError as exc:
            handler._send_json({"success": False, "error": str(exc)}, status=403)
            return
        for (cfg, _overrides), p_res in zip(probe_targets, probed, strict=True):
            p_res["transport"] = cfg.get("transport", "stdio")
            results.append(p_res)
    any_ok = any(r.get("ok") for r in results)
    handler._send_json(
        {
            "success": any_ok,
            "probed_count": len(results),
            "results": results,
        }
    )


def _probe_mcp_raw_config(handler: Any, body: dict[str, Any], raw_cfg: Any) -> None:
    """Probe servers parsed from an explicit config/config_text payload."""
    secret_findings = _mcp_hub_mod.detect_plaintext_secrets_in_mcp_config(raw_cfg)
    if secret_findings:
        handler._send_json(
            {
                "success": False,
                "error": secret_findings[0]["reason"],
                "secret_findings": secret_findings,
            },
            status=400,
        )
        return
    try:
        parsed_servers = _mcp_hub_mod.mcp_json_to_servers_list(
            raw_cfg, allow_unpinned=True
        )
    except Exception as exc:
        handler._send_json({"success": False, "error": str(exc)}, status=400)
        return
    old_servers = load_mcp_servers() if get_mcp_config_path().is_file() else []
    requested_names = body.get("servers")
    if isinstance(requested_names, list) and requested_names:
        req_set = {str(n).strip() for n in requested_names if str(n).strip()}
        target_servers = [s for s in parsed_servers if s.get("name") in req_set]
    else:
        diff = _mcp_hub_mod.diff_mcp_server_configs(old_servers, parsed_servers)
        changed_set = set(diff["added"]) | set(diff["modified"])
        if changed_set:
            target_servers = [
                s
                for s in parsed_servers
                if s.get("name") in changed_set and s.get("enabled", True)
            ]
        else:
            target_servers = [s for s in parsed_servers if s.get("enabled", True)]
    if len(target_servers) > 10:
        handler._send_json(
            {
                "success": False,
                "error": "Probe supports at most 10 servers per request.",
            },
            status=400,
        )
        return
    for srv_cfg in target_servers:
        try:
            _mcp_hub.validate_server_vault_scopes(
                srv_cfg,
                saved_servers=old_servers,
                allow_bind_unscoped=False,
                allow_unscoped=False,
            )
        except PermissionError as exc:
            handler._send_json({"success": False, "error": str(exc)}, status=403)
            return
    probe_results: list[dict[str, Any]] = []
    if target_servers:
        try:
            probe_results = _mcp_hub.probe_server_configs(
                target_servers,
                confirm_fn=lambda _req: True,
                allow_unpinned=True,
                timeout_sec=15.0,
            )
        except PermissionError as exc:
            handler._send_json({"success": False, "error": str(exc)}, status=403)
            return
    handler._send_json(
        {
            "success": True,
            "probed_count": len(probe_results),
            "results": probe_results,
        }
    )


def _probe_mcp_single_command(handler: Any, body: dict[str, Any], cmd: str) -> None:
    """Probe a single preview MCP command or HTTP endpoint."""
    name = str(body.get("name") or "").strip() or "preview-mcp"
    trans = str(body.get("transport") or "stdio").strip().lower()
    if trans in ("http", "sse", "streamable_http", "streamable-http"):
        is_loopback = mcp_client._is_loopback_http_url(cmd)
        try:
            mcp_client.validate_mcp_http_url(cmd, allow_private=is_loopback)
        except Exception as exc:
            handler._send_json(
                {"success": False, "error": f"Invalid MCP endpoint URL: {exc}"},
                status=400,
            )
            return
    else:
        try:
            mcp_client.parse_mcp_command_string(cmd, allow_unpinned=True)
        except Exception as exc:
            handler._send_json(
                {"success": False, "error": f"Invalid MCP command: {exc}"},
                status=400,
            )
            return
    try:
        safe_env, secret_env = _mcp_hub_mod.split_mcp_env_secrets(body.get("env"))
    except Exception as exc:
        handler._send_json(
            {"success": False, "error": f"Invalid MCP environment variables: {exc}"},
            status=400,
        )
        return

    overrides = dict(secret_env)
    secret_val = str(body.get("secret_value") or "").strip()
    secret_env_var = str(body.get("secret_env_var") or "").strip()
    if secret_val:
        if secret_env_var:
            overrides[secret_env_var] = secret_val
        else:
            overrides["__primary__"] = secret_val
    toolsets = [str(x).strip() for x in (body.get("toolsets") or []) if str(x).strip()]
    probe_cfg = {
        "name": name,
        "command": cmd,
        "transport": trans,
        "toolsets": toolsets,
        "read_only": bool(body.get("read_only", False)),
        "lockdown_mode": bool(body.get("lockdown_mode", True)),
        "dynamic_discovery": bool(body.get("dynamic_discovery", True)),
        "credential_ref": str(body.get("credential_ref") or "").strip(),
        "secret_env_var": secret_env_var,
        "env": safe_env,
    }
    try:
        _mcp_hub.validate_server_vault_scopes(
            probe_cfg,
            saved_servers=(
                load_mcp_servers() if get_mcp_config_path().is_file() else []
            ),
            allow_bind_unscoped=False,
            allow_unscoped=False,
        )
        p_res = _mcp_hub.probe_server_config(
            probe_cfg,
            secret_overrides=overrides,
            confirm_fn=lambda _req: True,
            allow_unpinned=True,
            timeout_sec=15.0,
        )
        p_res["transport"] = trans
        handler._send_json(
            {
                "success": True,
                "probed_count": 1,
                "result": p_res,
                "results": [p_res],
            }
        )
    except PermissionError as exc:
        handler._send_json({"success": False, "error": str(exc)}, status=403)
    except Exception as exc:
        handler._send_json({"success": False, "error": str(exc)}, status=400)


def handle_mcp_probe(handler: Any, body: dict[str, Any]) -> None:
    """Validate confirmation and probe MCP server configurations."""
    is_confirm = bool(body.get("confirm") or body.get("confirmed"))
    if not is_confirm:
        handler._send_json(
            {
                "success": False,
                "error": "Explicit user confirmation required (confirm: true).",
            },
            status=403,
        )
        return

    raw_mcp_json = body.get("mcp_json")
    raw_mcp_servers = body.get("mcpServers")
    if raw_mcp_json is not None or isinstance(raw_mcp_servers, dict):
        _probe_mcp_json_payload(handler, raw_mcp_json, raw_mcp_servers)
        return

    raw_cfg = body.get("config")
    if raw_cfg is None and isinstance(body.get("config_text"), str):
        try:
            raw_cfg = json.loads(body["config_text"])
        except json.JSONDecodeError as exc:
            handler._send_json(
                {"success": False, "error": f"Invalid JSON syntax: {exc}"},
                status=400,
            )
            return

    if raw_cfg is not None:
        _probe_mcp_raw_config(handler, body, raw_cfg)
        return

    cmd = str(body.get("command") or "").strip()
    if cmd:
        _probe_mcp_single_command(handler, body, cmd)
        return

    srv_name = str(body.get("name") or "").strip()
    saved = load_mcp_servers()
    if srv_name:
        match = next((s for s in saved if s.get("name") == srv_name), None)
        if not match:
            handler._send_json(
                {"success": False, "error": f"Unknown MCP server: {srv_name}"},
                status=404,
            )
            return
        target_servers = [match]
    else:
        target_servers = [s for s in saved if s.get("enabled", True)]

    if len(target_servers) > 10:
        handler._send_json(
            {
                "success": False,
                "error": "Probe supports at most 10 servers per request.",
            },
            status=400,
        )
        return

    for srv_cfg in target_servers:
        try:
            _mcp_hub.validate_server_vault_scopes(
                srv_cfg,
                saved_servers=saved,
                allow_bind_unscoped=False,
                allow_unscoped=False,
            )
        except PermissionError as exc:
            handler._send_json({"success": False, "error": str(exc)}, status=403)
            return

    probe_results: list[dict[str, Any]] = []
    if target_servers:
        try:
            probe_results = _mcp_hub.probe_server_configs(
                target_servers,
                confirm_fn=lambda _req: True,
                allow_unpinned=True,
                timeout_sec=15.0,
            )
        except PermissionError as exc:
            handler._send_json({"success": False, "error": str(exc)}, status=403)
            return
    handler._send_json(
        {
            "success": True,
            "probed_count": len(probe_results),
            "results": probe_results,
        }
    )
