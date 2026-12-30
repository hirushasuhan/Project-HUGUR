# ruff: noqa: E402, F841
"""Bridge HTTP route handlers for the `mcp` domain namespace."""

from __future__ import annotations

import json
import re
import sys
from typing import Any

sys.dont_write_bytecode = True

from ..auth import _get_workspace_graph_bridge, _mcp_apps_host, _WorkspaceAccessError
from ..lazy import (
    _desktop_abort_event,
    _mcp_hub_mod,
    _safe_asdict,
    asdict,
    mcp_client,
    openui_tools,
)
from ..logging_store import _log
from ..models_service import get_current_project_path, get_mcp_config_path
from ..presets import _mcp_hub, _mcp_vault, _plugin_mgr
from ..prompts import load_mcp_servers, save_mcp_servers
from ..router import RouteContext, RouteRegistry
from ..system_service import _get_enriched_mcp_servers, _get_vault_storage_metadata


def _get_route_15(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._send_json({"success": True, "resources": _mcp_apps_host.list_resources()})


def _get_route_16(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    uri_q = query_params.get("uri", [""])[0].strip()
    res = _mcp_apps_host.get_resource_payload(uri_q) if uri_q else None
    if res is None:
        self._send_json(
            {
                "success": False,
                "error": f"MCP App resource '{uri_q}' not found.",
            },
            status=404,
        )
    else:
        self._send_json({"success": True, "resource": res})


def _get_route_21(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._send_json({"success": True, "servers": _get_enriched_mcp_servers()})


def _get_route_22(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    servers = load_mcp_servers()
    live = _mcp_hub.get_live_clients()
    vault_refs = set(_mcp_vault.list_refs())
    enriched = []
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
        env_vals = (
            (s.get("env") or {}).values() if isinstance(s.get("env"), dict) else ()
        )
        hdr_vals = (
            (s.get("headers") or {}).values()
            if isinstance(s.get("headers"), dict)
            else ()
        )
        has_placeholder = any(
            _mcp_hub_mod.VAULT_PLACEHOLDER_SEARCH_RE.search(str(cfg_val))
            for cfg_val in (*env_vals, *hdr_vals)
        )
        item["has_vault_secret"] = bool(
            (item.get("credential_ref") and item["credential_ref"] in vault_refs)
            or has_placeholder
        )
        enriched.append(item)
    canonical_cfg = _mcp_hub_mod.servers_list_to_mcp_json(servers)
    vault_storage = _get_vault_storage_metadata()
    self._send_json(
        {
            "success": True,
            "config": canonical_cfg,
            "vault_refs": sorted(vault_refs),
            "servers": enriched,
            "storage_mode": vault_storage["storage_mode"],
            "storage_summary": vault_storage["storage_summary"],
        }
    )


def _get_route_23(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    q = query_params.get("q", [""])[0]
    do_refresh = query_params.get("refresh", ["0"])[0] in ("1", "true", "yes")
    if do_refresh:
        ok_sync, cat_items, sync_msg = _mcp_hub.sync_github_verified_catalog(q)
        self._send_json(
            {
                "success": True,
                "synced_live": ok_sync,
                "message": sync_msg,
                "catalog": cat_items,
            }
        )
    else:
        self._send_json(
            {
                "success": True,
                "synced_live": False,
                "catalog": _mcp_hub.search_registry_catalog(q),
            }
        )


def _get_route_24(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    q = query_params.get("q", [""])[0]
    srv = query_params.get("server", [""])[0] or None
    include_disabled = query_params.get("include_disabled", ["0"])[
        0
    ].strip().lower() in ("1", "true", "yes")
    default_lim = "100" if srv else "60"
    try:
        lim = max(1, min(int(query_params.get("limit", [default_lim])[0]), 100))
    except ValueError:
        lim = 100 if srv else 60
    tools = _mcp_hub.tool_index.search_tools(
        query=q,
        server=srv,
        limit=lim,
        include_schema=True,
        include_disabled=include_disabled,
    )
    self._send_json(
        {
            "success": True,
            "tools": tools,
            "compact_index": _mcp_hub.tool_index.compact_index_prompt(),
        }
    )


def _get_route_25(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    do_refresh = query_params.get("refresh", ["0"])[0].strip().lower() in (
        "1",
        "true",
        "yes",
    )
    res_list = [
        asdict(r) for r in mcp_client.MCPRegistry.list_all_resources(refresh=do_refresh)
    ]
    self._send_json({"success": True, "resources": res_list})


def _get_route_26(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    do_refresh = query_params.get("refresh", ["0"])[0].strip().lower() in (
        "1",
        "true",
        "yes",
    )
    prompts = [
        asdict(p) for p in mcp_client.MCPRegistry.list_all_prompts(refresh=do_refresh)
    ]
    proj_q = query_params.get("project_path", [""])[0].strip()
    plugin_cmds = _plugin_mgr.collect_plugin_slash_commands(project_path=proj_q)
    self._send_json(
        {"success": True, "prompts": prompts, "plugin_commands": plugin_cmds}
    )


def _get_route_27(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    self._send_json({"success": True, "events": _mcp_hub.get_firewall_log(limit=60)})


def _post_route_157(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    t_name = str(body.get("name") or "").strip()
    t_args = body.get("arguments") if isinstance(body.get("arguments"), dict) else {}
    is_confirm = bool(body.get("confirm") or body.get("confirmed"))
    if t_name == "desktop_abort":
        if not is_confirm:
            self._send_json(
                {
                    "success": False,
                    "needs_confirmation": True,
                    "error": "confirm required",
                },
                status=403,
            )
            return
        _desktop_abort_event.set()
        self._send_json({"success": True, "structuredContent": {"aborted": True}})
        return
    if t_name == "graph_affected":
        try:
            gb = _get_workspace_graph_bridge(
                str(t_args.get("project_path") or get_current_project_path() or "")
            )
        except _WorkspaceAccessError as ws_exc:
            self._send_json(
                {"success": False, "error": ws_exc.message},
                status=ws_exc.status_code,
            )
            return
        if gb is None:
            self._send_json(
                {"success": False, "error": "No workspace path active."},
                status=400,
            )
            return
        gb.ensure_index(incremental=True)
        aff = gb.affected([str(f) for f in (t_args.get("files") or [])], hops=2)
        self._send_json({"success": True, "structuredContent": _safe_asdict(aff)})
        return
    if t_name == "graph_reflect_annotate":
        if not is_confirm:
            self._send_json(
                {
                    "success": False,
                    "needs_confirmation": True,
                    "error": "confirm required",
                },
                status=403,
            )
            return
        try:
            gb = _get_workspace_graph_bridge(
                str(t_args.get("project_path") or get_current_project_path() or "")
            )
        except _WorkspaceAccessError as ws_exc:
            self._send_json(
                {"success": False, "error": ws_exc.message},
                status=ws_exc.status_code,
            )
            return
        if gb is None:
            self._send_json(
                {"success": False, "error": "No workspace path active."},
                status=400,
            )
            return
        try:
            rec = gb.reflector.record_outcome(
                outcome=str(t_args.get("outcome") or "useful"),
                note=str(t_args.get("note") or ""),
                code_node_ids=t_args.get("code_node_ids") or [],
                author_role="explorer_user",
            )
            self._send_json({"success": True, "structuredContent": _safe_asdict(rec)})
        except Exception as exc:
            self._send_json({"success": False, "error": str(exc)}, status=400)
        return
    dispatch_res = _mcp_apps_host.dispatch_app_tool_call(
        t_name, t_args, confirm=is_confirm
    )
    st_code = (
        403
        if dispatch_res.get("needs_confirmation")
        else (200 if dispatch_res.get("ok") else 400)
    )
    self._send_json(
        {"success": bool(dispatch_res.get("ok")), **dispatch_res},
        status=st_code,
    )


def _post_route_158(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    t_name = str(body.get("name") or "").strip()
    t_args = body.get("arguments") if isinstance(body.get("arguments"), dict) else {}
    is_confirm = bool(body.get("confirm") or body.get("confirmed"))
    st_code, t_res = openui_tools.execute_openui_tool(
        t_name,
        t_args,
        confirm=is_confirm,
        mcp_hub=_mcp_hub,
    )
    self._send_json(t_res, status=st_code)


def _post_route_159(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    name = body.get("name", "").strip()
    cmd = body.get("command", "").strip()
    trans = body.get("transport", "stdio").strip().lower()
    desc = body.get("description", "").strip()
    is_confirm = bool(body.get("confirm") or body.get("confirmed"))
    if not is_confirm:
        self._send_json(
            {
                "success": False,
                "error": "Explicit user confirmation required (confirm: true).",
            },
            status=403,
        )
    elif not name or not cmd:
        self._send_json(
            {
                "success": False,
                "error": "Server name and command/URL are required.",
            },
            status=400,
        )
    else:
        if trans in ("http", "sse", "streamable_http", "streamable-http"):
            is_loopback = mcp_client._is_loopback_http_url(cmd)
            try:
                mcp_client.validate_mcp_http_url(cmd, allow_private=is_loopback)
            except Exception as exc:
                self._send_json(
                    {
                        "success": False,
                        "error": f"Invalid MCP endpoint URL: {exc}",
                    },
                    status=400,
                )
                return
        else:
            try:
                mcp_client.parse_mcp_command_string(cmd, allow_unpinned=is_confirm)
            except Exception as exc:
                self._send_json(
                    {"success": False, "error": f"Invalid MCP command: {exc}"},
                    status=400,
                )
                return

        try:
            safe_env, secret_env = _mcp_hub_mod.split_mcp_env_secrets(body.get("env"))
        except Exception as exc:
            self._send_json(
                {
                    "success": False,
                    "error": f"Invalid MCP environment variables: {exc}",
                },
                status=400,
            )
            return

        safe_slug = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_") or "server"
        target_origin = (
            _mcp_hub_mod.normalize_mcp_origin(cmd)
            if trans in ("http", "sse", "streamable_http")
            else ""
        )
        origin_scope = [target_origin] if target_origin else []
        cred_ref = str(body.get("credential_ref") or "").strip()
        secret_val = str(body.get("secret_value") or "").strip()
        secret_env_var = str(body.get("secret_env_var") or "").strip()
        secret_env_refs: dict[str, str] = {}

        if secret_val:
            cred_ref = cred_ref or f"mcp_{safe_slug}"
            _mcp_vault.set_secret(
                cred_ref,
                secret_val,
                allowed_servers=[name],
                allowed_origins=origin_scope,
            )
            if secret_env_var:
                secret_env_refs[secret_env_var] = cred_ref

        for env_k, env_v in secret_env.items():
            if not env_v:
                continue
            env_slug = re.sub(r"[^a-z0-9_]+", "_", env_k.lower()).strip("_") or "secret"
            ref_id = f"mcp_{safe_slug}_{env_slug}"
            _mcp_vault.set_secret(
                ref_id,
                env_v,
                allowed_servers=[name],
                allowed_origins=origin_scope,
            )
            secret_env_refs[env_k] = ref_id
            if not cred_ref:
                cred_ref = ref_id
            if not secret_env_var:
                secret_env_var = env_k

        toolsets = [
            str(x).strip() for x in (body.get("toolsets") or []) if str(x).strip()
        ]
        entry = {
            "name": name,
            "command": cmd,
            "transport": trans,
            "description": desc or f"Custom {trans.upper()} MCP server",
            "toolsets": toolsets,
            "read_only": bool(body.get("read_only", False)),
            "lockdown_mode": bool(body.get("lockdown_mode", False)),
            "dynamic_discovery": bool(body.get("dynamic_discovery", True)),
            "credential_ref": cred_ref,
            "secret_env_var": secret_env_var,
            "secret_env_refs": secret_env_refs,
            "env": safe_env,
            "enabled": True,
        }
        servers = load_mcp_servers()
        try:
            _mcp_hub.validate_server_vault_scopes(
                entry,
                saved_servers=servers,
                allow_bind_unscoped=True,
                allow_unscoped=False,
            )
        except PermissionError as exc:
            self._send_json(
                {"success": False, "error": str(exc)},
                status=403,
            )
            return
        existing = [s for s in servers if s.get("name") != name]
        existing.append(entry)
        ok_s = save_mcp_servers(existing)

        live_info: dict[str, Any] = {"connected": False}
        if bool(body.get("connect_now", False)):
            try:
                live_info = _mcp_hub.connect_server_config(
                    entry, confirm_fn=lambda _req: True, allow_unpinned=True
                )
            except Exception as exc:
                live_info = {"connected": False, "error": str(exc)}
        self._send_json({"success": ok_s, "servers": existing, "live": live_info})


def _post_route_160(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    raw_ref = str(body.get("ref") or "").strip()
    secret_val = str(body.get("value") or "").strip()
    clean_ref = re.sub(r"[^a-zA-Z0-9_\-:.]", "_", raw_ref).strip("_")
    if not clean_ref or not secret_val:
        self._send_json(
            {
                "success": False,
                "error": "Vault reference name and secret value are required.",
            },
            status=400,
        )
        return
    has_explicit_scope = any(
        k in body
        for k in (
            "server",
            "server_name",
            "allowed_servers",
            "url",
            "origin",
            "allowed_origins",
        )
    )
    allowed_servers_arg: list[str] | None = None
    allowed_origins_arg: list[str] | None = None
    if has_explicit_scope:
        srv_list: list[str] = []
        for key in ("server", "server_name"):
            val = str(body.get(key) or "").strip()
            if val:
                srv_list.append(val)
        raw_allowed_srvs = body.get("allowed_servers")
        if isinstance(raw_allowed_srvs, list):
            srv_list.extend(str(x).strip() for x in raw_allowed_srvs if str(x).strip())
        orig_list: list[str] = []
        for key in ("url", "origin"):
            val = str(body.get(key) or "").strip()
            if val:
                orig_list.append(val)
        raw_allowed_origs = body.get("allowed_origins")
        if isinstance(raw_allowed_origs, list):
            orig_list.extend(
                str(x).strip() for x in raw_allowed_origs if str(x).strip()
            )
        allowed_servers_arg = srv_list
        allowed_origins_arg = orig_list
    else:
        # Derive scope from existing saved MCP servers if any already reference this key
        derived_srvs: list[str] = []
        derived_origs: list[str] = []
        saved_existing = load_mcp_servers() if get_mcp_config_path().is_file() else []
        for srv in saved_existing:
            srv_refs = _mcp_hub_mod.extract_vault_refs_from_server_config(srv)
            if any(r.lower() == clean_ref.lower() for r in srv_refs):
                s_name = str(srv.get("name") or "").strip()
                if s_name:
                    derived_srvs.append(s_name)
                s_orig = _mcp_hub_mod.get_server_origin_from_config(srv)
                if s_orig:
                    derived_origs.append(s_orig)
        if derived_srvs or derived_origs:
            allowed_servers_arg = derived_srvs
            allowed_origins_arg = derived_origs
    try:
        _mcp_vault.set_secret(
            clean_ref,
            secret_val,
            allowed_servers=allowed_servers_arg,
            allowed_origins=allowed_origins_arg,
        )
        vault_storage = _get_vault_storage_metadata()
        self._send_json(
            {
                "success": True,
                "ref": clean_ref,
                "placeholder": f"${{VAULT:{clean_ref}}}",
                "vault_refs": _mcp_vault.list_refs(),
                "scope": _mcp_vault.get_secret_scope(clean_ref),
                "storage_mode": vault_storage["storage_mode"],
                "storage_summary": vault_storage["storage_summary"],
            }
        )
    except Exception as exc:
        self._send_json({"success": False, "error": str(exc)}, status=400)


def _post_route_161(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    raw_cfg = body.get("config")
    if raw_cfg is None and isinstance(body.get("config_text"), str):
        try:
            raw_cfg = json.loads(body["config_text"])
        except json.JSONDecodeError as exc:
            self._send_json(
                {"success": False, "error": f"Invalid JSON syntax: {exc}"},
                status=400,
            )
            return
    if not isinstance(raw_cfg, dict) or not isinstance(raw_cfg.get("mcpServers"), dict):
        self._send_json(
            {
                "success": False,
                "error": "Config must be a JSON object with an 'mcpServers' object.",
            },
            status=400,
        )
        return

    secret_findings = _mcp_hub_mod.detect_plaintext_secrets_in_mcp_config(raw_cfg)
    if secret_findings:
        self._send_json(
            {
                "success": False,
                "error": secret_findings[0]["reason"],
                "secret_findings": secret_findings,
            },
            status=400,
        )
        return

    try:
        new_servers = _mcp_hub_mod.mcp_json_to_servers_list(
            raw_cfg, allow_unpinned=True
        )
    except Exception as exc:
        self._send_json({"success": False, "error": str(exc)}, status=400)
        return

    old_servers = load_mcp_servers()
    for srv_cfg in new_servers:
        try:
            _mcp_hub.validate_server_vault_scopes(
                srv_cfg,
                saved_servers=old_servers,
                allow_bind_unscoped=False,
                allow_unscoped=True,
            )
        except PermissionError as exc:
            self._send_json(
                {"success": False, "error": str(exc)},
                status=403,
            )
            return

    diff = _mcp_hub_mod.diff_mcp_server_configs(old_servers, new_servers)
    if bool(body.get("dry_run", False)):
        self._send_json(
            {
                "success": True,
                "valid": True,
                "diff": diff,
                "servers_count": len(new_servers),
            }
        )
        return

    is_confirm = bool(body.get("confirm") or body.get("confirmed"))
    if not is_confirm:
        self._send_json(
            {
                "success": False,
                "error": "Explicit user confirmation required (confirm: true).",
                "diff": diff,
            },
            status=403,
        )
        return

    for srv_cfg in new_servers:
        try:
            _mcp_hub.validate_server_vault_scopes(
                srv_cfg,
                saved_servers=old_servers,
                allow_bind_unscoped=True,
                allow_unscoped=False,
            )
        except PermissionError as exc:
            self._send_json(
                {"success": False, "error": str(exc)},
                status=403,
            )
            return

    ok_save = save_mcp_servers(new_servers)
    if not ok_save:
        self._send_json(
            {"success": False, "error": "Failed to persist mcp_servers.json."},
            status=500,
        )
        return

    new_by_name = {s["name"]: s for s in new_servers}
    for removed_name in diff["removed"]:
        _mcp_hub.disconnect_server(removed_name)
    for mod_name in diff["modified"]:
        if not new_by_name.get(mod_name, {}).get("enabled", True):
            _mcp_hub.disconnect_server(mod_name)

    reconnect_results: dict[str, Any] = {}
    connect_changed = bool(body.get("connect_changed", True))
    if connect_changed:
        changed_names = list(diff["added"]) + list(diff["modified"])
        changed_targets: list[tuple[str, dict[str, Any]]] = []
        for srv_name in changed_names:
            srv_cfg = new_by_name.get(srv_name)
            if not srv_cfg or not srv_cfg.get("enabled", True):
                continue
            changed_targets.append((srv_name, srv_cfg))
        if changed_targets:
            batch_results = _mcp_hub.connect_server_configs(
                [cfg for _name, cfg in changed_targets],
                confirm_fn=lambda _req: True,
                allow_unpinned=True,
            )
            for (srv_name, _cfg), res in zip(
                changed_targets, batch_results, strict=False
            ):
                if res.get("connected"):
                    reconnect_results[srv_name] = res
                else:
                    reconnect_results[srv_name] = {
                        "connected": False,
                        "error": str(res.get("error") or ""),
                    }

    self._send_json(
        {
            "success": True,
            "diff": diff,
            "config": _mcp_hub_mod.servers_list_to_mcp_json(new_servers),
            "servers": new_servers,
            "reconnect_results": reconnect_results,
        }
    )


def _post_route_162(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    is_confirm = bool(body.get("confirm") or body.get("confirmed"))
    if not is_confirm:
        self._send_json(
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
        payload = (
            raw_mcp_json
            if raw_mcp_json is not None
            else {"mcpServers": raw_mcp_servers}
        )
        try:
            parsed = _mcp_hub_mod.parse_mcp_json_config(payload, allow_unpinned=True)
        except Exception as exc:
            self._send_json({"success": False, "error": str(exc)}, status=400)
            return
        if len(parsed) > 10:
            self._send_json(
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
            if item_trans in (
                "http",
                "sse",
                "streamable_http",
                "streamable-http",
            ):
                try:
                    mcp_client.validate_mcp_loopback_port(item_cmd)
                except Exception as exc:
                    self._send_json(
                        {
                            "success": False,
                            "error": f"Invalid MCP endpoint URL: {exc}",
                        },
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
            if item_trans in (
                "http",
                "sse",
                "streamable_http",
                "streamable-http",
            ):
                is_loopback = mcp_client._is_loopback_http_url(item_cmd)
                try:
                    mcp_client.validate_mcp_http_url(
                        item_cmd, allow_private=is_loopback
                    )
                except Exception as exc:
                    self._send_json(
                        {
                            "success": False,
                            "error": f"Invalid MCP endpoint URL: {exc}",
                        },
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
                self._send_json(
                    {"success": False, "error": str(exc)},
                    status=403,
                )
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
                self._send_json(
                    {"success": False, "error": str(exc)},
                    status=403,
                )
                return
            for (cfg, _overrides), p_res in zip(probe_targets, probed, strict=False):
                p_res["transport"] = cfg.get("transport", "stdio")
                results.append(p_res)
        any_ok = any(r.get("ok") for r in results)
        self._send_json(
            {
                "success": any_ok,
                "probed_count": len(results),
                "results": results,
            }
        )
        return

    raw_cfg = body.get("config")
    if raw_cfg is None and isinstance(body.get("config_text"), str):
        try:
            raw_cfg = json.loads(body["config_text"])
        except json.JSONDecodeError as exc:
            self._send_json(
                {"success": False, "error": f"Invalid JSON syntax: {exc}"},
                status=400,
            )
            return

    if raw_cfg is not None:
        secret_findings = _mcp_hub_mod.detect_plaintext_secrets_in_mcp_config(raw_cfg)
        if secret_findings:
            self._send_json(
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
            self._send_json({"success": False, "error": str(exc)}, status=400)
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
            self._send_json(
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
                self._send_json(
                    {"success": False, "error": str(exc)},
                    status=403,
                )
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
                self._send_json(
                    {"success": False, "error": str(exc)},
                    status=403,
                )
                return
        self._send_json(
            {
                "success": True,
                "probed_count": len(probe_results),
                "results": probe_results,
            }
        )
        return

    cmd = str(body.get("command") or "").strip()
    if cmd:
        name = str(body.get("name") or "").strip() or "preview-mcp"
        trans = str(body.get("transport") or "stdio").strip().lower()
        if trans in ("http", "sse", "streamable_http", "streamable-http"):
            is_loopback = mcp_client._is_loopback_http_url(cmd)
            try:
                mcp_client.validate_mcp_http_url(cmd, allow_private=is_loopback)
            except Exception as exc:
                self._send_json(
                    {
                        "success": False,
                        "error": f"Invalid MCP endpoint URL: {exc}",
                    },
                    status=400,
                )
                return
        else:
            try:
                mcp_client.parse_mcp_command_string(cmd, allow_unpinned=True)
            except Exception as exc:
                self._send_json(
                    {"success": False, "error": f"Invalid MCP command: {exc}"},
                    status=400,
                )
                return
        try:
            safe_env, secret_env = _mcp_hub_mod.split_mcp_env_secrets(body.get("env"))
        except Exception as exc:
            self._send_json(
                {
                    "success": False,
                    "error": f"Invalid MCP environment variables: {exc}",
                },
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
        toolsets = [
            str(x).strip() for x in (body.get("toolsets") or []) if str(x).strip()
        ]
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
            self._send_json(
                {
                    "success": True,
                    "probed_count": 1,
                    "result": p_res,
                    "results": [p_res],
                }
            )
        except PermissionError as exc:
            self._send_json({"success": False, "error": str(exc)}, status=403)
        except Exception as exc:
            self._send_json({"success": False, "error": str(exc)}, status=400)
        return

    srv_name = str(body.get("name") or "").strip()
    saved = load_mcp_servers()
    if srv_name:
        match = next((s for s in saved if s.get("name") == srv_name), None)
        if not match:
            self._send_json(
                {
                    "success": False,
                    "error": f"Unknown MCP server: {srv_name}",
                },
                status=404,
            )
            return
        target_servers = [match]
    else:
        target_servers = [s for s in saved if s.get("enabled", True)]

    if len(target_servers) > 10:
        self._send_json(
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
            self._send_json({"success": False, "error": str(exc)}, status=403)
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
            self._send_json({"success": False, "error": str(exc)}, status=403)
            return
    self._send_json(
        {
            "success": True,
            "probed_count": len(probe_results),
            "results": probe_results,
        }
    )


def _post_route_163(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    is_confirm = bool(body.get("confirm") or body.get("confirmed"))
    if not is_confirm:
        self._send_json(
            {
                "success": False,
                "error": "Explicit user confirmation required (confirm: true).",
            },
            status=403,
        )
        return

    raw_mcp_json = body.get("mcp_json")
    raw_mcp_servers = body.get("mcpServers")
    payload = (
        raw_mcp_json
        if raw_mcp_json is not None
        else (
            {"mcpServers": raw_mcp_servers}
            if isinstance(raw_mcp_servers, dict)
            else None
        )
    )
    if payload is None:
        self._send_json(
            {
                "success": False,
                "error": 'Provide "mcp_json" or "mcpServers" payload.',
            },
            status=400,
        )
        return

    try:
        parsed = _mcp_hub_mod.parse_mcp_json_config(payload, allow_unpinned=True)
    except Exception as exc:
        self._send_json({"success": False, "error": str(exc)}, status=400)
        return

    connect_now = bool(body.get("connect_now", True))
    servers = load_mcp_servers()
    by_name: dict[str, dict[str, Any]] = {
        str(s.get("name")): s for s in servers if s.get("name")
    }
    import_results: list[dict[str, Any]] = []
    imported_count = 0
    connected_count = 0
    valid_entries: list[tuple[int, str, dict[str, Any]]] = []
    final_idx_by_name: dict[str, int] = {}

    for item in parsed:
        name = str(item.get("name") or "").strip()
        if not item.get("valid"):
            import_results.append(
                {
                    "name": name,
                    "transport": item.get("transport", "stdio"),
                    "saved": False,
                    "connected": False,
                    "error": item.get("error", "Invalid server configuration"),
                }
            )
            continue

        safe_slug = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_") or "server"
        item_origin = _mcp_hub_mod.get_server_origin_from_config(item)
        item_origin_scope = [item_origin] if item_origin else []
        secret_env_refs: dict[str, str] = {}
        secret_header_refs: dict[str, str] = {}
        primary_cred_ref = ""
        primary_secret_env_var = ""

        for env_k, env_v in (item.get("secret_env") or {}).items():
            if not env_v:
                continue
            env_slug = re.sub(r"[^a-z0-9_]+", "_", env_k.lower()).strip("_") or "secret"
            ref_id = f"mcp_{safe_slug}_{env_slug}"
            _mcp_vault.set_secret(
                ref_id,
                env_v,
                allowed_servers=[name],
                allowed_origins=item_origin_scope,
            )
            secret_env_refs[env_k] = ref_id
            if not primary_cred_ref:
                primary_cred_ref = ref_id
                primary_secret_env_var = env_k

        for hdr_k, hdr_v in (item.get("secret_headers") or {}).items():
            if not hdr_v:
                continue
            hdr_slug = re.sub(r"[^a-z0-9_]+", "_", hdr_k.lower()).strip("_") or "header"
            ref_id = f"mcp_{safe_slug}_hdr_{hdr_slug}"
            _mcp_vault.set_secret(
                ref_id,
                hdr_v,
                allowed_servers=[name],
                allowed_origins=item_origin_scope,
            )
            secret_header_refs[hdr_k] = ref_id
            if not primary_cred_ref:
                primary_cred_ref = ref_id

        entry: dict[str, Any] = {
            "name": name,
            "command": item["command"],
            "transport": item["transport"],
            "description": item.get("description")
            or f"Imported {item['transport'].upper()} MCP server",
            "toolsets": item.get("toolsets") or [],
            "read_only": bool(item.get("read_only", False)),
            "lockdown_mode": bool(item.get("lockdown_mode", True)),
            "dynamic_discovery": True,
            "credential_ref": primary_cred_ref,
            "secret_env_var": primary_secret_env_var,
            "secret_env_refs": secret_env_refs,
            "secret_header_refs": secret_header_refs,
            "env": item.get("env") or {},
            "headers": item.get("headers") or {},
            "enabled": True,
        }
        by_name[name] = entry
        imported_count += 1

        result_idx = len(import_results)
        import_results.append(
            {
                "name": name,
                "transport": entry["transport"],
                "saved": True,
                "connected": False,
                "tools_count": 0,
                "vaulted_env_vars": list(secret_env_refs.keys()),
                "vaulted_headers": list(secret_header_refs.keys()),
                "safe_env_vars": list((entry.get("env") or {}).keys()),
                "error": "",
            }
        )
        valid_entries.append((result_idx, name, entry))
        final_idx_by_name[name] = result_idx

    if connect_now and valid_entries:
        connect_targets = [
            (idx, entry)
            for idx, name, entry in valid_entries
            if final_idx_by_name.get(name) == idx
        ]
        if connect_targets:
            batch_results = _mcp_hub.connect_server_configs(
                [entry for _idx, entry in connect_targets],
                confirm_fn=lambda _req: True,
                allow_unpinned=True,
            )
            for (res_idx, _entry), live_info in zip(
                connect_targets, batch_results, strict=False
            ):
                is_connected = bool(live_info.get("connected"))
                if is_connected:
                    connected_count += 1
                import_results[res_idx]["connected"] = is_connected
                import_results[res_idx]["tools_count"] = int(
                    live_info.get("tools_count") or 0
                )
                import_results[res_idx]["error"] = str(live_info.get("error") or "")

    final_servers = list(by_name.values())
    ok_save = save_mcp_servers(final_servers) if imported_count > 0 else False
    self._send_json(
        {
            "success": bool(ok_save and imported_count > 0),
            "imported_count": imported_count,
            "connected_count": connected_count,
            "results": import_results,
            "servers": final_servers,
        },
        status=200 if imported_count > 0 else 400,
    )


def _post_route_164(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    name = body.get("name", "").strip()
    _mcp_hub.disconnect_server(name)
    servers = load_mcp_servers()
    filtered = [s for s in servers if s.get("name") != name]
    ok_d = save_mcp_servers(filtered)
    self._send_json({"success": ok_d, "servers": filtered})


def _post_route_165(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    name = body.get("name", "").strip()
    has_enabled = "enabled" in body
    val = bool(body.get("enabled", True))
    is_confirm = bool(body.get("confirm") or body.get("confirmed"))
    if not is_confirm:
        self._send_json(
            {
                "success": False,
                "error": "Explicit user confirmation required (confirm: true).",
            },
            status=403,
        )
        return

    def _parse_tool_name_list(field_name: str) -> list[str] | None:
        if field_name not in body:
            return None
        raw_val = body.get(field_name)
        if not isinstance(raw_val, list):
            raise ValueError(f"'{field_name}' must be a list of tool names.")
        if len(raw_val) > 500:
            raise ValueError(f"'{field_name}' exceeds maximum of 500 entries.")
        cleaned: list[str] = []
        seen: set[str] = set()
        for entry in raw_val:
            if not isinstance(entry, str):
                raise ValueError(f"'{field_name}' entries must be strings.")
            tok = entry.strip()
            if not tok:
                continue
            if any(ch in tok for ch in ("\x00", "\r", "\n")):
                raise ValueError(
                    f"'{field_name}' entry contains invalid control characters."
                )
            if tok not in seen:
                seen.add(tok)
                cleaned.append(tok)
        return cleaned

    try:
        parsed_allowed = _parse_tool_name_list("allowed_tools")
        parsed_excluded = _parse_tool_name_list("excluded_tools")
    except ValueError as exc:
        self._send_json({"success": False, "error": str(exc)}, status=400)
        return

    servers = load_mcp_servers()
    target_cfg = None
    for s in servers:
        if s.get("name") == name:
            if has_enabled:
                s["enabled"] = val
            else:
                val = bool(s.get("enabled", True))
            if "read_only" in body:
                s["read_only"] = bool(body["read_only"])
            if "lockdown_mode" in body:
                s["lockdown_mode"] = bool(body["lockdown_mode"])
            if parsed_allowed is not None:
                s["allowed_tools"] = parsed_allowed
            if parsed_excluded is not None:
                s["excluded_tools"] = parsed_excluded
            target_cfg = s
    ok_t = save_mcp_servers(servers)
    if not val:
        _mcp_hub.disconnect_server(name)
    elif target_cfg is not None:
        _mcp_hub.update_server_policy(name, target_cfg)
        if bool(body.get("connect_now", False)):
            try:
                _mcp_hub.connect_server_config(
                    target_cfg,
                    confirm_fn=lambda _req: True,
                    allow_unpinned=True,
                )
            except Exception:
                _log.debug(
                    "PAIBridgeHandler.do_POST (line 5569) suppressed exception",
                    exc_info=True,
                )
    self._send_json({"success": ok_t, "servers": servers})


def _post_route_166(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    name = body.get("name", "").strip()
    if not (body.get("confirm") or body.get("confirmed")):
        self._send_json(
            {
                "success": False,
                "error": "Explicit user confirmation required (confirm: true).",
            },
            status=403,
        )
        return
    cfg = next((s for s in load_mcp_servers() if s.get("name") == name), None)
    if not cfg:
        self._send_json(
            {"success": False, "error": f"Unknown MCP server: {name}"},
            status=404,
        )
        return
    cfg_trans = str(cfg.get("transport") or "stdio").strip().lower()
    cfg_cmd = str(cfg.get("command") or cfg.get("url") or "").strip()
    if cfg_trans in ("http", "sse", "streamable_http", "streamable-http"):
        is_loopback = mcp_client._is_loopback_http_url(cfg_cmd)
        try:
            mcp_client.validate_mcp_http_url(cfg_cmd, allow_private=is_loopback)
        except Exception as exc:
            self._send_json(
                {
                    "success": False,
                    "error": f"Invalid MCP endpoint URL: {exc}",
                },
                status=400,
            )
            return
    try:
        info = _mcp_hub.connect_server_config(
            cfg, confirm_fn=lambda _req: True, allow_unpinned=True
        )
        self._send_json({"success": True, "live": info})
    except PermissionError as exc:
        self._send_json({"success": False, "error": str(exc)}, status=403)
    except Exception as exc:
        self._send_json({"success": False, "error": str(exc)}, status=400)


def _post_route_167(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    srv = str(body.get("server", "")).strip()
    tool_name = str(body.get("tool", "")).strip()
    args = body.get("arguments") if isinstance(body.get("arguments"), dict) else {}
    is_confirm = bool(body.get("confirm") or body.get("confirmed"))
    is_deny = bool(
        body.get("deny") or str(body.get("decision") or "").strip().lower() == "deny"
    )
    allow_session = bool(body.get("allow_session", False)) and is_confirm
    tainted = bool(body.get("tainted", False))
    if is_deny:
        deny_reason = str(body.get("reason") or "").strip() or "Denied by user"
        _mcp_hub.record_tool_denial(
            server=srv,
            tool_name=tool_name,
            tainted=tainted,
            reason=deny_reason,
        )
        self._send_json(
            {
                "success": True,
                "denied": True,
                "status": "denied",
                "server": srv,
                "tool": tool_name,
                "message": f"Denied {srv}:{tool_name}",
            }
        )
        return
    try:
        res = _mcp_hub.execute_tool(
            server=srv,
            tool_name=tool_name,
            arguments=args,
            tainted=tainted,
            confirm=(lambda _req: True) if is_confirm else None,
            allow_session=allow_session,
        )
        self._send_json(
            {
                "success": not res.is_error,
                "result": res.sanitized_text or res.raw_text,
                "tainted": res.tainted,
                "secret_redacted": res.secret_redacted,
                "session_approved": _mcp_hub.is_tool_session_approved(srv, tool_name),
            }
        )
    except Exception as exc:
        self._send_json(
            {"success": False, "error": str(exc)},
            status=403 if "PermissionDenied" in type(exc).__name__ else 400,
        )


def _post_route_168(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    srv = str(body.get("server", "")).strip()
    uri = str(body.get("uri", "")).strip()
    client = _mcp_hub.get_live_clients().get(srv)
    if not client:
        self._send_json(
            {"success": False, "error": f"Server '{srv}' not connected."},
            status=404,
        )
        return
    try:
        wrapped, redacted = client.read_resource(uri)
        self._send_json(
            {
                "success": True,
                "content": wrapped,
                "secret_redacted": redacted,
                "tainted": True,
            }
        )
    except Exception as exc:
        self._send_json({"success": False, "error": str(exc)}, status=400)


def _post_route_169(self: Any, ctx: RouteContext) -> None:
    path = ctx.path
    query_params = ctx.query_params
    body = ctx.body
    schema = (
        body.get("requestedSchema")
        if isinstance(body.get("requestedSchema"), dict)
        else {}
    )
    bad_field = mcp_client.is_secret_elicitation_schema(schema)
    if bad_field:
        self._send_json(
            {
                "success": False,
                "allowed": False,
                "error": f"Elicitation Form Mode cannot request secret field '{bad_field}'.",
            },
            status=400,
        )
    else:
        self._send_json({"success": True, "allowed": True})


def register_routes(registry: RouteRegistry) -> None:
    """Register all `mcp` routes on the central RouteRegistry."""
    registry.register("GET", "/api/mcp_apps/list", _get_route_15, namespace="mcp")
    registry.register("GET", "/api/mcp_apps/resource", _get_route_16, namespace="mcp")
    registry.register("GET", "/api/mcp/list", _get_route_21, namespace="mcp")
    registry.register("GET", "/api/mcp/config_json", _get_route_22, namespace="mcp")
    registry.register("GET", "/api/mcp/registry", _get_route_23, namespace="mcp")
    registry.register("GET", "/api/mcp/tools", _get_route_24, namespace="mcp")
    registry.register("GET", "/api/mcp/resources", _get_route_25, namespace="mcp")
    registry.register("GET", "/api/mcp/prompts", _get_route_26, namespace="mcp")
    registry.register("GET", "/api/mcp/firewall", _get_route_27, namespace="mcp")
    registry.register("POST", "/api/mcp_apps/call", _post_route_157, namespace="mcp")
    registry.register("POST", "/api/openui/tool_call", _post_route_158, namespace="mcp")
    registry.register("POST", "/api/mcp/save", _post_route_159, namespace="mcp")
    registry.register("POST", "/api/mcp/vault_secret", _post_route_160, namespace="mcp")
    registry.register("POST", "/api/mcp/config_json", _post_route_161, namespace="mcp")
    registry.register("POST", "/api/mcp/probe", _post_route_162, namespace="mcp")
    registry.register("POST", "/api/mcp/import", _post_route_163, namespace="mcp")
    registry.register("POST", "/api/mcp/delete", _post_route_164, namespace="mcp")
    registry.register("POST", "/api/mcp/toggle", _post_route_165, namespace="mcp")
    registry.register("POST", "/api/mcp/connect", _post_route_166, namespace="mcp")
    registry.register("POST", "/api/mcp/call_tool", _post_route_167, namespace="mcp")
    registry.register(
        "POST", "/api/mcp/resource_read", _post_route_168, namespace="mcp"
    )
    registry.register(
        "POST", "/api/mcp/elicitation_check", _post_route_169, namespace="mcp"
    )
