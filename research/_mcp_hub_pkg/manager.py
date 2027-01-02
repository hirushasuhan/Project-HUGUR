"""Internal manager submodule for research.mcp_hub."""

from __future__ import annotations

import concurrent.futures
import contextlib
import json
import os
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from research import mcp_client
from research._mcp_hub_pkg.catalog import (
    _VALID_ENV_KEY_RE,
    BUILTIN_MCP_REGISTRY_CATALOG,
)
from research._mcp_hub_pkg.config_sync import (
    ToolFirewallRecord,
    ToolIndex,
    resolve_vault_placeholders_in_env,
    resolve_vault_placeholders_in_headers,
)
from research._mcp_hub_pkg.vault import (
    VAULT_PLACEHOLDER_SEARCH_RE,
    MCPVaultManager,
    _builtin_vault_scope_for_ref,
    _clean_vault_ref_name,
    extract_vault_refs_from_server_config,
    get_server_origin_from_config,
    normalize_mcp_origin,
)
from research.capabilities import Risk, ToolRequest


class MCPHubManager:
    """Manages persistent MCP configs, runtime connections, ToolFirewall logs, and ToolIndex."""

    def __init__(
        self,
        config_path: Path | None = None,
        vault: MCPVaultManager | None = None,
        offline_check_fn: Callable[[], bool] | None = None,
    ) -> None:
        self.config_path = config_path or (Path.home() / ".pai" / "mcp_servers.json")
        self.vault = vault or MCPVaultManager()
        self.offline_check_fn = offline_check_fn
        self._lock = threading.Lock()
        self._firewall_log: list[ToolFirewallRecord] = []
        self._clients: dict[str, mcp_client.MCPClient] = {}
        self._session_approved_tools: set[tuple[str, str]] = set()
        self.tool_index = ToolIndex(self)

    def get_live_clients(self) -> dict[str, mcp_client.MCPClient]:
        with self._lock:
            return dict(self._clients)

    def record_firewall_event(
        self,
        server: str,
        tool: str,
        risk: str,
        allowed: bool,
        reason: str,
        tainted: bool,
        duration_ms: float = 0.0,
    ) -> None:
        with self._lock:
            rec = ToolFirewallRecord(
                seq=len(self._firewall_log) + 1,
                timestamp=time.time(),
                server=server,
                tool=tool,
                risk=risk,
                allowed=allowed,
                reason=reason[:220],
                tainted=tainted,
                duration_ms=round(duration_ms, 2),
            )
            self._firewall_log.append(rec)
            if len(self._firewall_log) > 250:
                self._firewall_log = self._firewall_log[-250:]

    def get_firewall_log(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return [r.to_dict() for r in reversed(self._firewall_log[-max(1, limit) :])]

    @staticmethod
    def build_policy_from_config(cfg: dict[str, Any]) -> mcp_client.MCPServerPolicy:
        cmd_or_url = str(cfg.get("command") or cfg.get("url") or "").strip()
        is_loopback = mcp_client._is_loopback_http_url(cmd_or_url)
        if is_loopback:
            mcp_client.validate_mcp_loopback_port(cmd_or_url)
        return mcp_client.MCPServerPolicy(
            read_only=bool(cfg.get("read_only", False)),
            lockdown_mode=bool(cfg.get("lockdown_mode", False)),
            dynamic_discovery=bool(cfg.get("dynamic_discovery", True)),
            toolsets=tuple(
                str(x) for x in (cfg.get("toolsets") or []) if str(x).strip()
            ),
            allowed_tools=tuple(
                str(x) for x in (cfg.get("allowed_tools") or []) if str(x).strip()
            ),
            excluded_tools=tuple(
                str(x) for x in (cfg.get("excluded_tools") or []) if str(x).strip()
            ),
            allow_loopback_http=bool(cfg.get("allow_loopback", is_loopback)),
        )

    @staticmethod
    def _build_runtime_env_and_args(
        cfg: dict[str, Any],
        cmd_tokens: list[str],
        secret_value: str | None = None,
        secret_env_map: dict[str, str] | None = None,
    ) -> tuple[list[str], dict[str, str]]:
        """Builds a scrubbed runtime env with validated non-secret pairs, GitHub flags, and vaulted secrets."""
        tokens = list(cmd_tokens)
        safe_extra: dict[str, str] = {}

        raw_env = cfg.get("env")
        if isinstance(raw_env, dict):
            for k, v in raw_env.items():
                if not isinstance(k, str) or not k.strip():
                    raise ValueError("MCP env keys must be non-empty strings.")
                if v is None:
                    continue
                safe_extra[k.strip()] = str(v)

        name_low = str(cfg.get("name", "")).lower()
        is_github_mcp = "github" in name_low or any(
            "github-mcp-server" in t for t in tokens
        )

        toolsets = [
            str(x).strip() for x in (cfg.get("toolsets") or []) if str(x).strip()
        ]
        if is_github_mcp:
            if toolsets:
                safe_extra["GITHUB_TOOLSETS"] = ",".join(toolsets)
            if cfg.get("read_only"):
                safe_extra["GITHUB_READ_ONLY"] = "1"
            if cfg.get("lockdown_mode"):
                safe_extra["GITHUB_LOCKDOWN_MODE"] = "1"
            if cfg.get("dynamic_discovery", True):
                safe_extra["GITHUB_DYNAMIC_TOOLSETS"] = "1"

        # Scrub host env and validate all non-secret pairs through build_safe_mcp_env
        runtime_env = mcp_client.build_safe_mcp_env(safe_extra)

        # Inject one or more vaulted secret refs AFTER host scrubbing
        injected_secrets: dict[str, str] = {}
        if secret_env_map:
            for sk, sv in secret_env_map.items():
                clean_sk = str(sk or "").strip()
                if clean_sk and sv:
                    if not _VALID_ENV_KEY_RE.match(clean_sk):
                        raise ValueError(
                            f"Invalid secret environment variable name: '{sk}'"
                        )
                    if any(c in str(sv) for c in ("\x00", "\r", "\n")):
                        raise ValueError(
                            f"Invalid control characters in vaulted secret for '{clean_sk}'"
                        )
                    injected_secrets[clean_sk] = str(sv)

        secret_env = str(
            cfg.get("secret_env_var")
            or ("GITHUB_PERSONAL_ACCESS_TOKEN" if is_github_mcp else "")
        ).strip()
        if secret_value and secret_env and secret_env not in injected_secrets:
            if not _VALID_ENV_KEY_RE.match(secret_env):
                raise ValueError(
                    f"Invalid secret environment variable name: '{secret_env}'"
                )
            if any(c in str(secret_value) for c in ("\x00", "\r", "\n")):
                raise ValueError(
                    f"Invalid control characters in vaulted secret for '{secret_env}'"
                )
            injected_secrets[secret_env] = str(secret_value)

        for sk, sv in injected_secrets.items():
            if os.name == "nt":
                for existing_k in [
                    ek for ek in runtime_env if ek.lower() == sk.lower()
                ]:
                    del runtime_env[existing_k]
            runtime_env[sk] = sv

        return tokens, runtime_env

    def _load_saved_servers(self) -> list[dict[str, Any]]:
        """Reads persisted mcp_servers.json (list or canonical mcpServers dict) without raising."""
        if not self.config_path or not self.config_path.is_file():
            return []
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
        except Exception:
            return []
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        if isinstance(data, dict) and isinstance(data.get("mcpServers"), dict):
            out: list[dict[str, Any]] = []
            for srv_name, srv_cfg in data["mcpServers"].items():
                if isinstance(srv_cfg, dict):
                    merged = dict(srv_cfg)
                    merged.setdefault("name", str(srv_name))
                    out.append(merged)
            return out
        return []

    def migrate_legacy_vault_scopes(
        self,
        refs: Sequence[str] | None = None,
        saved_servers: Sequence[dict[str, Any]] | None = None,
    ) -> None:
        """Binds legacy unscoped vault entries to their configured server(s) and origin(s)."""
        target_refs = list(refs) if refs is not None else self.vault.list_refs()
        if not target_refs:
            return
        servers_snapshot: list[dict[str, Any]] | None = (
            list(saved_servers) if saved_servers is not None else None
        )
        for ref in target_refs:
            scope = self.vault.get_secret_scope(ref)
            if scope is None or scope.get("has_explicit_scope"):
                continue
            if servers_snapshot is None:
                servers_snapshot = self._load_saved_servers()
            derived_servers: list[str] = []
            derived_origins: list[str] = []
            clean_ref = _clean_vault_ref_name(ref)
            for srv in servers_snapshot:
                srv_refs = extract_vault_refs_from_server_config(srv)
                if any(r.lower() == clean_ref.lower() for r in srv_refs):
                    s_name = str(srv.get("name") or "").strip()
                    if s_name:
                        derived_servers.append(s_name)
                    s_origin = get_server_origin_from_config(srv)
                    if s_origin:
                        derived_origins.append(s_origin)
            if not derived_servers and not derived_origins:
                b_servers, b_origins = _builtin_vault_scope_for_ref(clean_ref)
                derived_servers.extend(b_servers)
                derived_origins.extend(b_origins)
            if derived_servers or derived_origins:
                self.vault.bind_scope(
                    clean_ref,
                    allowed_servers=derived_servers,
                    allowed_origins=derived_origins,
                    overwrite=False,
                )

    def validate_server_vault_scopes(
        self,
        cfg: dict[str, Any],
        *,
        saved_servers: Sequence[dict[str, Any]] | None = None,
        allow_bind_unscoped: bool = False,
        allow_unscoped: bool = False,
    ) -> None:
        """Validates that every vault reference in `cfg` is authorized for its server and origin."""
        refs = extract_vault_refs_from_server_config(cfg)
        if not refs:
            return
        self.migrate_legacy_vault_scopes(refs, saved_servers=saved_servers)
        server_name = str(cfg.get("name") or "").strip()
        target_origin = get_server_origin_from_config(cfg)
        for ref in refs:
            self.vault.check_scope(
                ref,
                server_name=server_name,
                origin=target_origin,
                require_scope=not allow_unscoped,
                allow_bind_unscoped=allow_bind_unscoped,
            )

    def _resolve_vaulted_secrets(
        self,
        cfg: dict[str, Any],
        secret_overrides: dict[str, str] | None = None,
        *,
        server_name: str | None = None,
        origin: str | None = None,
        require_scope: bool = True,
        allow_bind_unscoped: bool = False,
    ) -> tuple[str | None, dict[str, str], dict[str, str]]:
        """Resolves vaulted primary secret, multi-secret env map, and secret HTTP headers."""
        target_server = (
            server_name
            if server_name is not None
            else str(cfg.get("name") or "").strip()
        )
        target_origin = (
            origin if origin is not None else get_server_origin_from_config(cfg)
        )
        secret_ref = str(cfg.get("credential_ref") or "").strip()
        secret_val = (
            self.vault.get_secret(
                secret_ref,
                server_name=target_server,
                origin=target_origin,
                require_scope=require_scope,
                allow_bind_unscoped=allow_bind_unscoped,
            )
            if secret_ref
            else None
        )

        secret_env_map: dict[str, str] = {}
        raw_refs = cfg.get("secret_env_refs")
        if isinstance(raw_refs, dict):
            for env_k, ref_id in raw_refs.items():
                if (
                    isinstance(env_k, str)
                    and isinstance(ref_id, str)
                    and env_k.strip()
                    and ref_id.strip()
                ):
                    resolved = self.vault.get_secret(
                        ref_id.strip(),
                        server_name=target_server,
                        origin=target_origin,
                        require_scope=require_scope,
                        allow_bind_unscoped=allow_bind_unscoped,
                    )
                    if resolved:
                        secret_env_map[env_k.strip()] = resolved

        secret_header_map: dict[str, str] = {}
        raw_hdr_refs = cfg.get("secret_header_refs")
        if isinstance(raw_hdr_refs, dict):
            for hdr_k, ref_id in raw_hdr_refs.items():
                if (
                    isinstance(hdr_k, str)
                    and isinstance(ref_id, str)
                    and hdr_k.strip()
                    and ref_id.strip()
                ):
                    resolved = self.vault.get_secret(
                        ref_id.strip(),
                        server_name=target_server,
                        origin=target_origin,
                        require_scope=require_scope,
                        allow_bind_unscoped=allow_bind_unscoped,
                    )
                    if resolved:
                        secret_header_map[hdr_k.strip()] = resolved

        if secret_overrides:
            for k, v in secret_overrides.items():
                if not isinstance(k, str) or not v:
                    continue
                if k == "__primary__":
                    secret_val = str(v)
                elif k.startswith("header:"):
                    secret_header_map[k[7:]] = str(v)
                else:
                    secret_env_map[k] = str(v)

        return secret_val, secret_env_map, secret_header_map

    def _build_transport_for_config(
        self,
        cfg: dict[str, Any],
        policy: mcp_client.MCPServerPolicy,
        approver: Callable[[ToolRequest], bool],
        allow_unpinned: bool = False,
        secret_overrides: dict[str, str] | None = None,
        timeout_sec: float | None = None,
        allow_bind_unscoped: bool = False,
    ) -> mcp_client.MCPTransport:
        """Builds a validated STDIO or Streamable HTTP transport with scoped ${VAULT:<ref>} and secret ref resolution."""
        name = str(cfg.get("name") or "").strip()
        transport_kind = str(cfg.get("transport") or "stdio").strip().lower()
        cmd_or_url = str(cfg.get("command") or cfg.get("url") or "").strip()
        if not name or not cmd_or_url:
            raise ValueError("MCP config requires non-empty name and command/url.")

        target_origin = (
            normalize_mcp_origin(cmd_or_url)
            if transport_kind in ("http", "sse", "streamable_http", "streamable-http")
            else None
        )
        self.migrate_legacy_vault_scopes(extract_vault_refs_from_server_config(cfg))

        secret_val, secret_env_map, secret_header_map = self._resolve_vaulted_secrets(
            cfg,
            secret_overrides=secret_overrides,
            server_name=name,
            origin=target_origin,
            require_scope=True,
            allow_bind_unscoped=allow_bind_unscoped,
        )

        if transport_kind in ("http", "sse", "streamable_http"):
            raw_headers = dict(cfg.get("headers") or {})
            headers = resolve_vault_placeholders_in_headers(
                raw_headers,
                self.vault,
                server_name=name,
                origin=target_origin,
                require_scope=True,
                allow_bind_unscoped=allow_bind_unscoped,
            )
            for hk, hv in secret_header_map.items():
                headers[hk] = hv
            raw_hdr_refs = cfg.get("secret_header_refs")
            has_secret_header_refs = isinstance(raw_hdr_refs, dict) and any(
                isinstance(hk, str)
                and isinstance(ref_id, str)
                and hk.strip()
                and ref_id.strip()
                for hk, ref_id in raw_hdr_refs.items()
            )
            has_auth_header = any(k.lower() == "authorization" for k in headers)
            if (
                secret_val
                and not secret_header_map
                and not has_secret_header_refs
                and not has_auth_header
                and not any(
                    VAULT_PLACEHOLDER_SEARCH_RE.search(str(v))
                    for v in raw_headers.values()
                )
            ):
                headers["Authorization"] = f"Bearer {secret_val}"
            if policy.toolsets:
                headers["X-MCP-Toolsets"] = ",".join(policy.toolsets)
            if policy.read_only:
                headers["X-MCP-Readonly"] = "1"
            if policy.lockdown_mode:
                headers["X-MCP-Lockdown"] = "1"
            return mcp_client.StreamableHttpMCPTransport(
                url=cmd_or_url,
                headers=headers,
                timeout_sec=15.0 if timeout_sec is None else float(timeout_sec),
                allow_loopback=policy.allow_loopback_http,
                offline_check_fn=self.offline_check_fn,
                confirm=approver,
                require_confirmation=True,
            )

        parsed_tokens = mcp_client.parse_mcp_command_string(
            cmd_or_url, allow_unpinned=allow_unpinned
        )
        # Resolve custom env map (${VAULT:<ref>} placeholders -> vaulted_only, non-secrets -> non_secret_env)
        non_secret_env, vaulted_only = resolve_vault_placeholders_in_env(
            cfg.get("env") if isinstance(cfg.get("env"), dict) else None,
            self.vault,
            server_name=name,
            origin=None,
            require_scope=True,
            allow_bind_unscoped=allow_bind_unscoped,
        )
        cfg_for_runtime = dict(cfg)
        cfg_for_runtime["env"] = non_secret_env
        tokens, _runtime_env = self._build_runtime_env_and_args(
            cfg_for_runtime,
            parsed_tokens,
            secret_value=secret_val,
            secret_env_map=secret_env_map,
        )

        # Merge legacy GitHub flags & vaulted secrets
        is_github_mcp = "github" in name.lower() or any(
            "github-mcp-server" in tok.lower() or "github" in tok.lower()
            for tok in tokens
        )
        if is_github_mcp:
            toolsets = [
                str(x).strip() for x in (cfg.get("toolsets") or []) if str(x).strip()
            ]
            if toolsets:
                non_secret_env.setdefault("GITHUB_TOOLSETS", ",".join(toolsets))
            if cfg.get("read_only"):
                non_secret_env.setdefault("GITHUB_READ_ONLY", "1")
            if cfg.get("lockdown_mode"):
                non_secret_env.setdefault("GITHUB_LOCKDOWN_MODE", "1")
            if cfg.get("dynamic_discovery", True):
                non_secret_env.setdefault("GITHUB_DYNAMIC_TOOLSETS", "1")

        if secret_env_map:
            for sk, sv in secret_env_map.items():
                clean_sk = str(sk or "").strip()
                if clean_sk and sv:
                    vaulted_only[clean_sk] = str(sv)
        secret_env_var = str(
            cfg.get("secret_env_var")
            or ("GITHUB_PERSONAL_ACCESS_TOKEN" if is_github_mcp else "")
        ).strip()
        if secret_val and secret_env_var and secret_env_var not in vaulted_only:
            vaulted_only[secret_env_var] = str(secret_val)

        return mcp_client.StdioMCPTransport(
            command=tokens,
            env=non_secret_env or None,
            vaulted_env=vaulted_only or None,
            confirm=approver,
            allow_unpinned=allow_unpinned,
            require_confirmation=True,
            timeout_sec=30.0 if timeout_sec is None else float(timeout_sec),
        )

    def connect_server_config(
        self,
        cfg: dict[str, Any],
        confirm_fn: Callable[[ToolRequest], bool] | None = None,
        allow_unpinned: bool = False,
    ) -> dict[str, Any]:
        """Connects a single configured MCP server live, returning tool/resource/prompt counts."""
        name = str(cfg.get("name") or "").strip()
        cmd_or_url = str(cfg.get("command") or cfg.get("url") or "").strip()
        if not name or not cmd_or_url:
            raise ValueError("MCP config requires non-empty name and command/url.")

        policy = self.build_policy_from_config(cfg)
        approver = confirm_fn or (lambda _req: True)
        transport = self._build_transport_for_config(
            cfg=cfg,
            policy=policy,
            approver=approver,
            allow_unpinned=allow_unpinned,
            allow_bind_unscoped=True,
        )

        client = mcp_client.MCPClient(name=name, transport=transport, policy=policy)
        try:
            client.initialize()
            tools = client.list_tools(apply_policy=True)
            resources = client.list_resources()
            prompts = client.list_prompts()
        except Exception:
            client.close()
            raise

        old_hub: mcp_client.MCPClient | None = None
        old_reg: mcp_client.MCPClient | None = None
        with self._lock:
            existing_hub = self._clients.get(name)
            if existing_hub is not None and existing_hub is not client:
                old_hub = existing_hub
            self._clients[name] = client
            with mcp_client.MCPRegistry._lock:
                existing_reg = mcp_client.MCPRegistry._servers.get(name)
                if (
                    existing_reg is not None
                    and existing_reg is not client
                    and existing_reg is not old_hub
                ):
                    old_reg = existing_reg
                mcp_client.MCPRegistry._servers[name] = client
        for old_client in (old_hub, old_reg):
            if old_client is not None:
                with contextlib.suppress(Exception):
                    old_client.close()

        return {
            "name": name,
            "connected": True,
            "protocol_version": client.protocol_version,
            "tools_count": len(tools),
            "resources_count": len(resources),
            "prompts_count": len(prompts),
            "read_only": policy.read_only,
            "lockdown_mode": policy.lockdown_mode,
        }

    def probe_server_config(
        self,
        cfg: dict[str, Any],
        secret_overrides: dict[str, str] | None = None,
        confirm_fn: Callable[[ToolRequest], bool] | None = None,
        allow_unpinned: bool = False,
        timeout_sec: float = 15.0,
    ) -> dict[str, Any]:
        """Performs a bounded read-only pre-save probe (initialize + tools/list) without mutating live hub state."""
        name = str(cfg.get("name") or "").strip() or "probe-server"
        cmd_or_url = str(cfg.get("command") or cfg.get("url") or "").strip()
        if not cmd_or_url:
            raise ValueError("MCP config requires non-empty name and command/url.")

        bounded_timeout = max(1.0, min(float(timeout_sec), 15.0))
        transport_kind = str(cfg.get("transport") or "stdio").strip().lower()
        base_policy = self.build_policy_from_config(cfg)
        probe_policy = mcp_client.MCPServerPolicy(
            read_only=True,
            lockdown_mode=True,
            dynamic_discovery=base_policy.dynamic_discovery,
            toolsets=base_policy.toolsets,
            allowed_tools=base_policy.allowed_tools,
            excluded_tools=base_policy.excluded_tools,
            allow_loopback_http=base_policy.allow_loopback_http,
        )
        approver = confirm_fn or (lambda _req: True)
        transport = self._build_transport_for_config(
            cfg=cfg,
            policy=probe_policy,
            approver=approver,
            allow_unpinned=allow_unpinned,
            secret_overrides=secret_overrides,
            timeout_sec=bounded_timeout,
            allow_bind_unscoped=False,
        )
        client = mcp_client.MCPClient(
            name=name, transport=transport, policy=base_policy
        )
        result_box: dict[str, Any] = {}
        err_box: list[BaseException] = []

        def _worker() -> None:
            try:
                client.initialize()
                tools = client.list_tools(apply_policy=True)
                resources = client.list_resources()
                prompts = client.list_prompts()
                tool_items = []
                for t in tools:
                    schema = (
                        t.input_schema
                        if isinstance(t.input_schema, dict)
                        else {"type": "object", "properties": {}}
                    )
                    tool_items.append(
                        {
                            "server": name,
                            "tool": t.name,
                            "toolset": t.toolset,
                            "risk": t.risk.name,
                            "description": t.description,
                            "input_schema": schema,
                            "inputSchema": schema,
                            "read_only_policy": base_policy.read_only,
                            "lockdown_policy": base_policy.lockdown_mode,
                        }
                    )
                result_box["data"] = {
                    "name": name,
                    "transport": transport_kind,
                    "ok": True,
                    "protocol_version": client.protocol_version,
                    "tools_count": len(tool_items),
                    "resources_count": len(resources),
                    "prompts_count": len(prompts),
                    "tools": tool_items,
                }
            except BaseException as exc:  # pragma: no cover - propagated below
                err_box.append(exc)

        worker: threading.Thread | None = None
        try:
            worker = threading.Thread(target=_worker, daemon=True)
            worker.start()
            worker.join(timeout=bounded_timeout)
            if worker.is_alive():
                raise TimeoutError(
                    f"MCP probe for '{name}' timed out after {bounded_timeout:.0f}s."
                )
            if err_box:
                raise err_box[0]
            if "data" not in result_box:
                raise RuntimeError(
                    "MCP probe completed without returning discovery data."
                )
            return result_box["data"]
        finally:
            try:
                client.close()
            except Exception:
                with contextlib.suppress(Exception):
                    transport.close()
            if worker is not None and worker.is_alive():
                worker.join(timeout=1.0)

    MAX_BATCH_WORKERS: int = 8

    def connect_server_configs(
        self,
        configs: Sequence[dict[str, Any]],
        confirm_fn: Callable[[ToolRequest], bool] | None = None,
        allow_unpinned: bool = False,
        max_workers: int | None = None,
    ) -> list[dict[str, Any]]:
        """Connects multiple MCP server configs concurrently with a bounded thread pool.

        Preserves input order, isolates per-server failures, and deduplicates duplicate
        server names so only the final entry per name is connected (preventing races on
        ``self._clients[name]``).
        """
        targets = list(configs)
        if not targets:
            return []

        def _connect_one(cfg: dict[str, Any]) -> dict[str, Any]:
            name = str(cfg.get("name") or "").strip()
            try:
                return self.connect_server_config(
                    cfg,
                    confirm_fn=confirm_fn,
                    allow_unpinned=allow_unpinned,
                )
            except Exception as exc:
                return {
                    "name": name,
                    "connected": False,
                    "error": str(exc),
                }

        last_idx_by_name: dict[str, int] = {}
        for idx, cfg in enumerate(targets):
            name = str(cfg.get("name") or "").strip()
            if name:
                last_idx_by_name[name] = idx

        results_by_idx: dict[int, dict[str, Any]] = {}
        unique_targets: list[tuple[int, dict[str, Any]]] = []
        for idx, cfg in enumerate(targets):
            name = str(cfg.get("name") or "").strip()
            if name and last_idx_by_name.get(name) != idx:
                results_by_idx[idx] = {
                    "name": name,
                    "connected": False,
                    "error": "Superseded by later config with the same server name.",
                }
                continue
            unique_targets.append((idx, cfg))

        if len(unique_targets) == 1:
            idx, cfg = unique_targets[0]
            results_by_idx[idx] = _connect_one(cfg)
        elif unique_targets:
            worker_cap = (
                self.MAX_BATCH_WORKERS
                if max_workers is None
                else max(1, int(max_workers))
            )
            pool_size = max(1, min(worker_cap, len(unique_targets)))
            pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=pool_size,
                thread_name_prefix="mcp-connect",
            )
            try:
                future_to_idx: dict[concurrent.futures.Future, int] = {
                    pool.submit(_connect_one, cfg): idx for idx, cfg in unique_targets
                }
                for fut in concurrent.futures.as_completed(future_to_idx):
                    idx = future_to_idx[fut]
                    results_by_idx[idx] = fut.result()
            finally:
                pool.shutdown(wait=True)

        return [results_by_idx[i] for i in range(len(targets))]

    def probe_server_configs(
        self,
        targets: Sequence[
            dict[str, Any] | tuple[dict[str, Any], dict[str, str] | None]
        ],
        confirm_fn: Callable[[ToolRequest], bool] | None = None,
        allow_unpinned: bool = False,
        timeout_sec: float = 15.0,
        max_workers: int | None = None,
    ) -> list[dict[str, Any]]:
        """Probes multiple MCP server configs concurrently with a bounded thread pool.

        Each item in ``targets`` may be either a config dict or a ``(cfg, secret_overrides)``
        tuple. Preserves input order, isolates per-server failures, and cancels pending
        futures cleanly if any probe raises ``PermissionError`` or exceeds the bounded
        timeout.
        """
        raw_targets = list(targets)
        if not raw_targets:
            return []

        bounded_timeout = max(1.0, min(float(timeout_sec), 15.0))
        normalized: list[tuple[dict[str, Any], dict[str, str] | None]] = []
        for item in raw_targets:
            if isinstance(item, tuple):
                cfg, overrides = item
                normalized.append((cfg, overrides))
            else:
                normalized.append((item, None))

        def _probe_error_result(
            cfg: dict[str, Any], exc: BaseException
        ) -> dict[str, Any]:
            return {
                "name": str(cfg.get("name") or ""),
                "transport": str(cfg.get("transport") or "stdio"),
                "ok": False,
                "tools_count": 0,
                "tools": [],
                "error": str(exc),
            }

        def _probe_one(
            cfg: dict[str, Any], overrides: dict[str, str] | None
        ) -> dict[str, Any]:
            return self.probe_server_config(
                cfg,
                secret_overrides=overrides,
                confirm_fn=confirm_fn,
                allow_unpinned=allow_unpinned,
                timeout_sec=bounded_timeout,
            )

        if len(normalized) == 1:
            cfg, overrides = normalized[0]
            try:
                return [_probe_one(cfg, overrides)]
            except PermissionError:
                raise
            except Exception as exc:
                return [_probe_error_result(cfg, exc)]

        worker_cap = (
            self.MAX_BATCH_WORKERS if max_workers is None else max(1, int(max_workers))
        )
        pool_size = max(1, min(worker_cap, len(normalized)))
        waves = (len(normalized) + pool_size - 1) // pool_size
        overall_timeout = (bounded_timeout + 2.0) * waves

        results_by_idx: dict[int, dict[str, Any]] = {}
        aborted = False
        pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=pool_size,
            thread_name_prefix="mcp-probe",
        )
        try:
            future_to_meta: dict[
                concurrent.futures.Future, tuple[int, dict[str, Any]]
            ] = {}
            for idx, (cfg, overrides) in enumerate(normalized):
                fut = pool.submit(_probe_one, cfg, overrides)
                future_to_meta[fut] = (idx, cfg)

            try:
                for fut in concurrent.futures.as_completed(
                    future_to_meta, timeout=overall_timeout
                ):
                    idx, cfg = future_to_meta[fut]
                    try:
                        results_by_idx[idx] = fut.result()
                    except PermissionError:
                        aborted = True
                        for pending in future_to_meta:
                            if not pending.done():
                                pending.cancel()
                        raise
                    except Exception as exc:
                        results_by_idx[idx] = _probe_error_result(cfg, exc)
            except concurrent.futures.TimeoutError:
                aborted = True
                for fut, (idx, cfg) in future_to_meta.items():
                    if idx in results_by_idx:
                        continue
                    if fut.done():
                        try:
                            results_by_idx[idx] = fut.result()
                        except PermissionError:
                            for pending in future_to_meta:
                                if not pending.done():
                                    pending.cancel()
                            raise
                        except Exception as exc:
                            results_by_idx[idx] = _probe_error_result(cfg, exc)
                    else:
                        fut.cancel()
                        name = str(cfg.get("name") or "").strip() or "probe-server"
                        results_by_idx[idx] = _probe_error_result(
                            cfg,
                            TimeoutError(
                                f"MCP probe for '{name}' timed out after {bounded_timeout:.0f}s."
                            ),
                        )
        finally:
            pool.shutdown(wait=not aborted, cancel_futures=aborted)

        return [results_by_idx[i] for i in range(len(normalized))]

    def disconnect_server(self, name: str) -> None:
        with self._lock:
            old = self._clients.pop(name, None)
            self._session_approved_tools = {
                pair for pair in self._session_approved_tools if pair[0] != name
            }
            with mcp_client.MCPRegistry._lock:
                reg_old = mcp_client.MCPRegistry._servers.pop(name, None)
        if old is not None:
            with contextlib.suppress(Exception):
                old.close()
        if reg_old is not None and reg_old is not old:
            with contextlib.suppress(Exception):
                reg_old.close()

    def register_client_for_session(self, client: mcp_client.MCPClient) -> None:
        """Registers an already-instantiated MCPClient (e.g. in-process WindowsMCP or test double)."""
        old_hub: mcp_client.MCPClient | None = None
        old_reg: mcp_client.MCPClient | None = None
        with self._lock:
            existing_hub = self._clients.get(client.name)
            if existing_hub is not None and existing_hub is not client:
                old_hub = existing_hub
            self._clients[client.name] = client
            with mcp_client.MCPRegistry._lock:
                existing_reg = mcp_client.MCPRegistry._servers.get(client.name)
                if (
                    existing_reg is not None
                    and existing_reg is not client
                    and existing_reg is not old_hub
                ):
                    old_reg = existing_reg
                mcp_client.MCPRegistry._servers[client.name] = client
        for old_client in (old_hub, old_reg):
            if old_client is not None:
                with contextlib.suppress(Exception):
                    old_client.close()

    def is_tool_readonly(self, server: str, tool_name: str) -> bool:
        """Returns True only when a connected server exposes `tool_name` as Risk.READ under server policy."""
        client = self.get_live_clients().get(server)
        if client is None:
            return False
        tdef = client.available_tools.get(tool_name)
        if tdef is None:
            return False
        if not client._tool_permitted_by_policy(tdef):
            return False
        return tdef.risk == Risk.READ

    def grant_session_tool_approval(self, server: str, tool_name: str) -> None:
        """Grants an in-memory session-scoped approval for (server, tool_name)."""
        srv = str(server or "").strip()
        tool = str(tool_name or "").strip()
        if not srv or not tool:
            return
        with self._lock:
            self._session_approved_tools.add((srv, tool))

    def is_tool_session_approved(self, server: str, tool_name: str) -> bool:
        """Returns True when (server, tool_name) has an active in-memory session grant."""
        srv = str(server or "").strip()
        tool = str(tool_name or "").strip()
        with self._lock:
            return (srv, tool) in self._session_approved_tools

    def revoke_session_approvals(self, server: str | None = None) -> None:
        """Clears in-memory session approvals for one server or all servers."""
        with self._lock:
            if server is None:
                self._session_approved_tools.clear()
            else:
                self._session_approved_tools = {
                    pair for pair in self._session_approved_tools if pair[0] != server
                }

    def update_server_policy(self, name: str, cfg: dict[str, Any]) -> bool:
        """Updates the live MCPServerPolicy on a connected client without reconnecting."""
        client = self.get_live_clients().get(name)
        if client is None:
            return False
        new_policy = self.build_policy_from_config(cfg)
        if hasattr(client, "apply_policy"):
            client.apply_policy(new_policy)
        else:
            client.policy = new_policy
        return True

    def record_tool_denial(
        self,
        server: str,
        tool_name: str,
        tainted: bool = False,
        reason: str = "Denied by user",
    ) -> None:
        """Records an explicit user denial event in the ToolFirewall audit log."""
        client = self.get_live_clients().get(server)
        tdef = None
        if client is not None:
            tdef = client.available_tools.get(tool_name) or getattr(
                client, "discovered_tools", {}
            ).get(tool_name)
        risk_label = tdef.risk.name if tdef else "DESTRUCTIVE"
        self.record_firewall_event(
            server=server,
            tool=tool_name,
            risk=risk_label,
            allowed=False,
            reason=reason or "Denied by user",
            tainted=bool(tainted or (client.policy.lockdown_mode if client else False)),
        )

    def execute_tool(
        self,
        server: str,
        tool_name: str,
        arguments: dict[str, Any],
        tainted: bool = False,
        confirm: Callable[[ToolRequest], bool] | None = None,
        allow_session: bool = False,
    ) -> mcp_client.MCPToolResult:
        """Executes an MCP tool through server policy, HITL confirmation, and ToolFirewall audit log."""
        t0 = time.perf_counter()
        client = self.get_live_clients().get(server)
        if client is None:
            self.record_firewall_event(
                server, tool_name, "UNKNOWN", False, "server not connected", tainted
            )
            raise KeyError(f"MCP server '{server}' is not connected.")

        tdef = client.available_tools.get(tool_name) or getattr(
            client, "discovered_tools", {}
        ).get(tool_name)
        risk_label = tdef.risk.name if tdef else "DESTRUCTIVE"

        # Server read_only and lockdown_mode always override session approvals.
        effective_confirm = confirm
        used_session_grant = False
        if (
            effective_confirm is None
            and not client.policy.lockdown_mode
            and not client.policy.read_only
            and self.is_tool_session_approved(server, tool_name)
        ):

            def _session_confirm(_req: ToolRequest) -> bool:
                return True

            effective_confirm = _session_confirm
            used_session_grant = True

        try:
            res = client.call_tool(
                tool_name=tool_name,
                arguments=arguments or {},
                confirm=effective_confirm,
                tainted=tainted,
            )
            if (
                allow_session
                and confirm is not None
                and not client.policy.lockdown_mode
                and not client.policy.read_only
            ):
                self.grant_session_tool_approval(server, tool_name)
            dur = (time.perf_counter() - t0) * 1000.0
            reason_note = (
                "secret redacted"
                if res.secret_redacted
                else (
                    "tool error"
                    if res.is_error
                    else (
                        "allowed (session)"
                        if (used_session_grant or allow_session)
                        else "allowed"
                    )
                )
            )
            self.record_firewall_event(
                server,
                tool_name,
                risk_label,
                not res.is_error,
                reason_note,
                tainted or client.policy.lockdown_mode,
                duration_ms=dur,
            )
            return res
        except Exception as exc:
            dur = (time.perf_counter() - t0) * 1000.0
            self.record_firewall_event(
                server, tool_name, risk_label, False, str(exc), tainted, duration_ms=dur
            )
            raise

    @staticmethod
    def search_registry_catalog(query: str = "") -> list[dict[str, Any]]:
        """Searches the offline curated GitHub-starred MCP Registry catalog (no unrequested network calls)."""
        q = (query or "").strip().lower()
        items = [dict(item) for item in BUILTIN_MCP_REGISTRY_CATALOG]
        if q:
            items = [
                item
                for item in items
                if q
                in f"{item['id']} {item['name']} {item['title']} {item['source']} {item['description']}".lower()
            ]
        items.sort(
            key=lambda it: (
                0
                if it.get("trust_tier") == "Official"
                else (1 if it.get("curated_repo") else 2),
                -int(it.get("github_stars") or 0),
            )
        )
        return items

    def sync_github_verified_catalog(
        self, query: str = "", timeout: float = 6.0
    ) -> tuple[bool, list[dict[str, Any]], str]:
        """Refreshes star counts & discovers high-star GitHub MCP servers under strict air-gap/SSRF guards."""
        if self.offline_check_fn is not None and not self.offline_check_fn():
            return (
                False,
                self.search_registry_catalog(query),
                "Offline Air-Gap Mode: Internet toggle must be enabled to sync live GitHub stars.",
            )

        if __package__ == "research":
            from research import internet_service
        else:
            from research import internet_service

        if not internet_service.is_internet_enabled():
            return (
                False,
                self.search_registry_catalog(query),
                "Offline Air-Gap Mode: Internet access is disabled.",
            )

        import urllib.parse
        import urllib.request

        catalog = self.search_registry_catalog(query)
        by_repo: dict[str, dict[str, Any]] = {
            str(it.get("source") or "").lower(): it
            for it in catalog
            if "/" in str(it.get("source") or "")
        }

        try:
            q_part = f"{query.strip()} " if query.strip() else ""
            gh_q = urllib.parse.quote_plus(
                f"{q_part}mcp server in:name,description stars:>2000"
            )
            api_url = f"https://api.github.com/search/repositories?q={gh_q}&sort=stars&order=desc&per_page=10"
            req = urllib.request.Request(
                api_url,
                headers={
                    "User-Agent": "HUGUR-Workstation-MCP-Registry/1.5",
                    "Accept": "application/vnd.github+json",
                },
            )
            with internet_service._guarded_urlopen(
                req, timeout=timeout, allow_private=False
            ) as resp:
                raw_bytes, _ = internet_service._read_bounded(resp, 512 * 1024)
                data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
            for repo_item in data.get("items") or []:
                full_name = str(repo_item.get("full_name") or "").strip()
                stars = int(repo_item.get("stargazers_count") or 0)
                if not full_name:
                    continue
                low_fn = full_name.lower()
                if low_fn in by_repo:
                    by_repo[low_fn]["github_stars"] = stars
                    if repo_item.get("html_url"):
                        by_repo[low_fn]["github_url"] = str(repo_item["html_url"])
        except Exception as exc:
            return (
                False,
                catalog,
                f"Could not reach GitHub API ({exc}); showing curated verified catalog.",
            )

        catalog.sort(
            key=lambda it: (
                0
                if it.get("trust_tier") == "Official"
                else (1 if it.get("curated_repo") else 2),
                -int(it.get("github_stars") or 0),
            )
        )
        return (
            True,
            catalog,
            f"Synced live GitHub repository stars for {len(catalog)} curated MCP servers.",
        )
