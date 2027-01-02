"""Internal config_sync submodule for research.mcp_hub."""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any

from research import ingest, mcp_client
from research._mcp_hub_pkg.vault import (
    VAULT_PLACEHOLDER_SEARCH_RE,
    MCPVaultManager,
)
from research.capabilities import Risk

_SENSITIVE_HEADER_KEY_RE = re.compile(
    r"^(authorization|proxy-authorization|x-api-key|api-key|x-auth-token|cookie)$|"
    r"(token|secret|api[_-]?key|password|passwd|credential|bearer)",
    re.IGNORECASE,
)


def _split_command_tokens(cmd_str: str) -> list[str]:
    """Splits a stored MCP command string into executable + args tokens safely across POSIX/Windows."""
    raw = (cmd_str or "").strip()
    if not raw:
        return []
    try:
        tokens = shlex.split(raw, posix=(os.name != "nt"))
    except ValueError:
        tokens = raw.split()
    cleaned: list[str] = []
    for tok in tokens:
        cleaned_tok = (
            tok[1:-1]
            if len(tok) >= 2
            and (
                (tok[0] == '"' and tok[-1] == '"') or (tok[0] == "'" and tok[-1] == "'")
            )
            else tok
        )
        if cleaned_tok:
            cleaned.append(cleaned_tok)
    return cleaned


def _format_command_string(tokens: Sequence[str]) -> str:
    """Joins validated command tokens into a command string compatible with parse_mcp_command_string."""
    parts: list[str] = []
    for tok in tokens:
        if any(ch.isspace() or ch in ('"', "'") for ch in tok):
            if os.name == "nt":
                if '"' not in tok:
                    parts.append(f'"{tok}"')
                elif "'" not in tok:
                    parts.append(f"'{tok}'")
                else:
                    parts.append(shlex.quote(tok))
            else:
                parts.append(shlex.quote(tok))
        else:
            parts.append(tok)
    return " ".join(parts)


def _strip_vault_placeholders(value: str) -> str:
    return VAULT_PLACEHOLDER_SEARCH_RE.sub("", value or "")


def _is_raw_secret_env_pair(key: str, value: str) -> str | None:
    """Returns a human-readable reason if an env key/value holds a raw secret outside ${VAULT:<ref>}."""
    if not value:
        return None
    has_placeholder = bool(VAULT_PLACEHOLDER_SEARCH_RE.search(value))
    residual = _strip_vault_placeholders(value).strip()
    if has_placeholder and not residual:
        return None
    if mcp_client._BLOCKED_ENV_KEY_RE.match(key):
        if not has_placeholder:
            return f"Environment variable '{key}' matches a secret key pattern and must use ${{VAULT:<ref>}}"
        if residual and (
            ingest.scan_secret_content(residual) is not None or len(residual) >= 8
        ):
            return f"Environment variable '{key}' contains plaintext content alongside a vault placeholder"
    check_val = residual if has_placeholder else value
    if check_val and (
        ingest.scan_secret_content(check_val) is not None
        or ingest.scan_secret_content(f"{key}={check_val}", file_path=".env")
        is not None
    ):
        return f"Environment variable '{key}' contains a detected plaintext secret; replace it with ${{VAULT:<ref>}}"
    return None


def _is_raw_secret_header_pair(key: str, value: str) -> str | None:
    """Returns a human-readable reason if a header holds a raw secret outside ${VAULT:<ref>}."""
    if not value:
        return None
    has_placeholder = bool(VAULT_PLACEHOLDER_SEARCH_RE.search(value))
    residual = _strip_vault_placeholders(value).strip()
    # Allow benign scheme prefixes like "Bearer " or "Token " when paired with a vault placeholder
    residual_no_scheme = re.sub(
        r"^(?:bearer|token|basic|apikey)\s*", "", residual, flags=re.IGNORECASE
    ).strip()
    if has_placeholder and not residual_no_scheme:
        return None
    if _SENSITIVE_HEADER_KEY_RE.search(key):
        if not has_placeholder:
            return f"Header '{key}' carries sensitive credentials and must use ${{VAULT:<ref>}}"
        if residual_no_scheme:
            return f"Header '{key}' contains plaintext credential data alongside a vault placeholder"
    check_val = residual_no_scheme if has_placeholder else value
    if check_val and ingest.scan_secret_content(check_val) is not None:
        return f"Header '{key}' contains a detected plaintext secret; replace it with ${{VAULT:<ref>}}"
    return None


def detect_plaintext_secrets_in_mcp_config(
    config: dict[str, Any],
) -> list[dict[str, str]]:
    """Scans a canonical mcp.json dict for raw secrets outside ${VAULT:<ref>} placeholders."""
    findings: list[dict[str, str]] = []
    if not isinstance(config, dict):
        return findings
    mcp_servers = config.get("mcpServers")
    if not isinstance(mcp_servers, dict):
        return findings
    for srv_name, srv_cfg in mcp_servers.items():
        if not isinstance(srv_cfg, dict):
            continue
        env_map = srv_cfg.get("env")
        if isinstance(env_map, dict):
            for k, v in env_map.items():
                if isinstance(k, str) and isinstance(v, str):
                    reason = _is_raw_secret_env_pair(k, v)
                    if reason:
                        findings.append(
                            {
                                "server": str(srv_name),
                                "location": "env",
                                "key": k,
                                "reason": reason,
                            }
                        )
        headers_map = srv_cfg.get("headers")
        if isinstance(headers_map, dict):
            for k, v in headers_map.items():
                if isinstance(k, str) and isinstance(v, str):
                    reason = _is_raw_secret_header_pair(k, v)
                    if reason:
                        findings.append(
                            {
                                "server": str(srv_name),
                                "location": "headers",
                                "key": k,
                                "reason": reason,
                            }
                        )
    return findings


def servers_list_to_mcp_json(servers: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Translates legacy/internal ~/.pai/mcp_servers.json list into canonical {'mcpServers': {...}}."""
    mcp_servers: dict[str, dict[str, Any]] = {}
    for srv in servers or ():
        if not isinstance(srv, dict):
            continue
        name = str(srv.get("name") or "").strip()
        if not name:
            continue
        transport = str(srv.get("transport") or "stdio").strip().lower()
        raw_cmd = str(srv.get("command") or srv.get("url") or "").strip()
        entry: dict[str, Any] = {}

        if transport in ("http", "sse", "streamable_http"):
            entry["url"] = raw_cmd
            if transport != "sse":
                entry["transport"] = transport
            headers: dict[str, str] = {}
            if isinstance(srv.get("headers"), dict):
                for hk, hv in srv["headers"].items():
                    if isinstance(hk, str) and isinstance(hv, str):
                        headers[hk] = hv
            raw_hdr_refs = srv.get("secret_header_refs")
            if isinstance(raw_hdr_refs, dict):
                existing_hdr_lower = {k.lower() for k in headers}
                for hk, ref_id in raw_hdr_refs.items():
                    if not isinstance(hk, str) or not isinstance(ref_id, str):
                        continue
                    clean_hk = hk.strip()
                    clean_ref = ref_id.strip()
                    if (
                        not clean_hk
                        or not clean_ref
                        or clean_hk.lower() in existing_hdr_lower
                    ):
                        continue
                    headers[clean_hk] = f"${{VAULT:{clean_ref}}}"
                    existing_hdr_lower.add(clean_hk.lower())
            cred_ref = str(srv.get("credential_ref") or "").strip()
            has_auth_header = any(k.lower() == "authorization" for k in headers)
            if (
                cred_ref
                and not has_auth_header
                and not any(
                    VAULT_PLACEHOLDER_SEARCH_RE.search(hv) for hv in headers.values()
                )
            ):
                headers["Authorization"] = f"Bearer ${{VAULT:{cred_ref}}}"
            if headers:
                entry["headers"] = headers
        else:
            raw_args = srv.get("args")
            if (
                isinstance(raw_args, list)
                and all(isinstance(a, str) for a in raw_args)
                and raw_cmd
                and " " not in raw_cmd
            ):
                entry["command"] = raw_cmd
                if raw_args:
                    entry["args"] = list(raw_args)
            else:
                tokens = _split_command_tokens(raw_cmd)
                if tokens:
                    entry["command"] = tokens[0]
                    if len(tokens) > 1:
                        entry["args"] = tokens[1:]
                elif raw_cmd:
                    entry["command"] = raw_cmd

            env_map: dict[str, str] = {}
            if isinstance(srv.get("env"), dict):
                for ek, ev in srv["env"].items():
                    if isinstance(ek, str) and isinstance(ev, str):
                        env_map[ek] = ev
            raw_env_refs = srv.get("secret_env_refs")
            if isinstance(raw_env_refs, dict):
                for ek, ref_id in raw_env_refs.items():
                    if not isinstance(ek, str) or not isinstance(ref_id, str):
                        continue
                    clean_ek = ek.strip()
                    clean_ref = ref_id.strip()
                    if not clean_ek or not clean_ref or clean_ek in env_map:
                        continue
                    env_map[clean_ek] = f"${{VAULT:{clean_ref}}}"
            cred_ref = str(srv.get("credential_ref") or "").strip()
            if cred_ref and not any(
                VAULT_PLACEHOLDER_SEARCH_RE.search(ev) for ev in env_map.values()
            ):
                is_github = "github" in name.lower() or "github" in raw_cmd.lower()
                sec_var = str(
                    srv.get("secret_env_var")
                    or ("GITHUB_PERSONAL_ACCESS_TOKEN" if is_github else "")
                ).strip()
                if sec_var:
                    env_map[sec_var] = f"${{VAULT:{cred_ref}}}"
            if env_map:
                entry["env"] = env_map

        toolsets = [
            str(x).strip() for x in (srv.get("toolsets") or []) if str(x).strip()
        ]
        if toolsets:
            entry["toolsets"] = toolsets
        allowed_tools = [
            str(x).strip() for x in (srv.get("allowed_tools") or []) if str(x).strip()
        ]
        if allowed_tools:
            entry["allowed_tools"] = allowed_tools
        excluded_tools = [
            str(x).strip() for x in (srv.get("excluded_tools") or []) if str(x).strip()
        ]
        if excluded_tools:
            entry["excluded_tools"] = excluded_tools
        if srv.get("read_only"):
            entry["readOnly"] = True
        if srv.get("lockdown_mode"):
            entry["lockdownGuard"] = True
        if srv.get("enabled") is False:
            entry["disabled"] = True
        desc = str(srv.get("description") or "").strip()
        if desc:
            entry["description"] = desc
        mcp_servers[name] = entry

    return {"mcpServers": mcp_servers}


def mcp_json_to_servers_list(
    config: dict[str, Any],
    allow_unpinned: bool = True,
) -> list[dict[str, Any]]:
    """Validates canonical {'mcpServers': {...}} and converts to internal server list format.

    Enforces:
      - No raw secret values outside ${VAULT:<ref>} placeholders in env or headers.
      - STDIO commands validated via validate_mcp_command and parse_mcp_command_string.
      - HTTP/SSE URLs validated via net_guard.validate_url.
    """
    if not isinstance(config, dict) or not isinstance(config.get("mcpServers"), dict):
        raise ValueError(
            "mcp.json must be a JSON object containing an 'mcpServers' object."
        )

    secret_findings = detect_plaintext_secrets_in_mcp_config(config)
    if secret_findings:
        first = secret_findings[0]
        raise ValueError(
            f"Raw secret rejected in server '{first['server']}' ({first['location']}.{first['key']}): "
            f"{first['reason']}"
        )

    servers_out: list[dict[str, Any]] = []
    for raw_name, raw_cfg in config["mcpServers"].items():
        name = str(raw_name or "").strip()
        if not name or any(c in name for c in ("\x00", "\r", "\n")):
            raise ValueError(f"Invalid MCP server name: {raw_name!r}")
        if not isinstance(raw_cfg, dict):
            raise ValueError(f"Server '{name}' configuration must be a JSON object.")

        url_val = str(
            raw_cfg.get("url")
            or raw_cfg.get("serverUrl")
            or raw_cfg.get("httpUrl")
            or ""
        ).strip()
        explicit_transport = (
            str(raw_cfg.get("transport") or raw_cfg.get("type") or "").strip().lower()
        )
        is_remote = bool(url_val) or explicit_transport in (
            "http",
            "sse",
            "streamable_http",
            "streamable-http",
        )

        env_out: dict[str, str] = {}
        headers_out: dict[str, str] = {}
        cred_ref = ""
        secret_env_var = ""

        if is_remote:
            endpoint = url_val or str(raw_cfg.get("command") or "").strip()
            if not endpoint:
                raise ValueError(
                    f"Remote MCP server '{name}' requires a non-empty 'url'."
                )
            normalized_transport = (
                "streamable_http"
                if explicit_transport == "streamable-http"
                else explicit_transport
            )
            transport = (
                normalized_transport
                if normalized_transport in ("http", "sse", "streamable_http")
                else "sse"
            )
            is_loopback = mcp_client._is_loopback_http_url(endpoint)
            mcp_client.validate_mcp_http_url(
                endpoint,
                allow_private=is_loopback,
                allow_loopback=is_loopback,
            )

            raw_headers = raw_cfg.get("headers")
            if raw_headers is not None:
                if not isinstance(raw_headers, dict):
                    raise ValueError(f"Server '{name}' 'headers' must be an object.")
                for hk, hv in raw_headers.items():
                    if (
                        not isinstance(hk, str)
                        or not isinstance(hv, str)
                        or not hk.strip()
                    ):
                        raise ValueError(
                            f"Server '{name}' headers must map non-empty strings to strings."
                        )
                    if any(c in hk for c in ("\x00", "\r", "\n")) or any(
                        c in hv for c in ("\x00", "\r", "\n")
                    ):
                        raise ValueError(
                            f"Server '{name}' header '{hk}' contains invalid control characters."
                        )
                    headers_out[hk] = hv
                    m = VAULT_PLACEHOLDER_SEARCH_RE.search(hv)
                    if m and not cred_ref:
                        cred_ref = m.group(1)

            cmd_stored = endpoint
            args_stored: list[str] = []
        else:
            transport = "stdio"
            cmd_field = str(raw_cfg.get("command") or "").strip()
            if not cmd_field:
                raise ValueError(
                    f"STDIO MCP server '{name}' requires a non-empty 'command'."
                )
            raw_args = raw_cfg.get("args")
            if raw_args is not None:
                if not isinstance(raw_args, list) or not all(
                    isinstance(a, str) for a in raw_args
                ):
                    raise ValueError(
                        f"Server '{name}' 'args' must be a list of strings."
                    )
                tokens = [cmd_field, *raw_args]
            else:
                tokens = _split_command_tokens(cmd_field)

            validated_tokens = mcp_client.validate_mcp_command(
                tokens, allow_unpinned=allow_unpinned
            )
            cmd_stored = _format_command_string(validated_tokens)
            # Also validate through parse_mcp_command_string so CLI/bridge/hub parsing stays consistent
            mcp_client.parse_mcp_command_string(
                cmd_stored, allow_unpinned=allow_unpinned
            )
            args_stored = validated_tokens[1:]

            raw_env = raw_cfg.get("env")
            if raw_env is not None:
                if not isinstance(raw_env, dict):
                    raise ValueError(f"Server '{name}' 'env' must be an object.")
                for ek, ev in raw_env.items():
                    if (
                        not isinstance(ek, str)
                        or not isinstance(ev, str)
                        or not ek.strip()
                    ):
                        raise ValueError(
                            f"Server '{name}' env must map non-empty strings to strings."
                        )
                    if (
                        "=" in ek
                        or any(c in ek for c in ("\x00", "\r", "\n"))
                        or any(c in ev for c in ("\x00", "\r", "\n"))
                    ):
                        raise ValueError(
                            f"Server '{name}' env variable '{ek}' contains invalid characters."
                        )
                    env_out[ek] = ev
                    m = VAULT_PLACEHOLDER_SEARCH_RE.search(ev)
                    if m and not cred_ref:
                        cred_ref = m.group(1)
                        secret_env_var = ek

        toolsets_raw = raw_cfg.get("toolsets") or []
        if not isinstance(toolsets_raw, list):
            raise ValueError(f"Server '{name}' 'toolsets' must be a list of strings.")
        toolsets = [str(x).strip() for x in toolsets_raw if str(x).strip()]

        allowed_tools_raw = raw_cfg.get("allowed_tools")
        if allowed_tools_raw is not None and not isinstance(allowed_tools_raw, list):
            raise ValueError(
                f"Server '{name}' 'allowed_tools' must be a list of strings."
            )
        allowed_tools = [
            str(x).strip() for x in (allowed_tools_raw or []) if str(x).strip()
        ]

        excluded_tools_raw = raw_cfg.get("excluded_tools")
        if excluded_tools_raw is not None and not isinstance(excluded_tools_raw, list):
            raise ValueError(
                f"Server '{name}' 'excluded_tools' must be a list of strings."
            )
        excluded_tools = [
            str(x).strip() for x in (excluded_tools_raw or []) if str(x).strip()
        ]

        read_only = bool(raw_cfg.get("readOnly", raw_cfg.get("read_only", False)))
        lockdown_mode = bool(
            raw_cfg.get("lockdownGuard", raw_cfg.get("lockdown_mode", False))
        )
        enabled = not bool(raw_cfg.get("disabled", False))
        if "enabled" in raw_cfg and "disabled" not in raw_cfg:
            enabled = bool(raw_cfg.get("enabled", True))
        desc = str(raw_cfg.get("description") or "").strip()

        item: dict[str, Any] = {
            "name": name,
            "command": cmd_stored,
            "transport": transport,
            "description": desc,
            "toolsets": toolsets,
            "read_only": read_only,
            "lockdown_mode": lockdown_mode,
            "dynamic_discovery": bool(raw_cfg.get("dynamic_discovery", True)),
            "credential_ref": cred_ref,
            "secret_env_var": secret_env_var,
            "enabled": enabled,
        }
        if args_stored:
            item["args"] = args_stored
        if allowed_tools:
            item["allowed_tools"] = allowed_tools
        if excluded_tools:
            item["excluded_tools"] = excluded_tools
        if env_out:
            item["env"] = env_out
        if headers_out:
            item["headers"] = headers_out
        servers_out.append(item)

    return servers_out


def diff_mcp_server_configs(
    old_servers: Sequence[dict[str, Any]],
    new_servers: Sequence[dict[str, Any]],
) -> dict[str, list[str]]:
    """Computes added, modified, removed, and unchanged server names between two configs."""
    old_map = servers_list_to_mcp_json(old_servers).get("mcpServers", {})
    new_map = servers_list_to_mcp_json(new_servers).get("mcpServers", {})
    added: list[str] = []
    modified: list[str] = []
    removed: list[str] = []
    unchanged: list[str] = []

    for name, new_cfg in new_map.items():
        if name not in old_map:
            added.append(name)
        elif old_map[name] != new_cfg:
            modified.append(name)
        else:
            unchanged.append(name)
    for name in old_map:
        if name not in new_map:
            removed.append(name)
    return {
        "added": added,
        "modified": modified,
        "removed": removed,
        "unchanged": unchanged,
    }


def resolve_vault_placeholders_in_env(
    env_map: dict[str, str] | None,
    vault: MCPVaultManager,
    *,
    server_name: str | None = None,
    origin: str | None = None,
    require_scope: bool = False,
    allow_bind_unscoped: bool = False,
) -> tuple[dict[str, str], dict[str, str]]:
    """Splits an env dict into (non_secret_env, vaulted_env), resolving ${VAULT:<ref>} placeholders.

    Vaulted values are returned exclusively in `vaulted_env` so `StdioMCPTransport` injects them
    only after `build_safe_mcp_env(non_secret_env)` scrubs host environment variables.
    """
    non_secret_env: dict[str, str] = {}
    vaulted_env: dict[str, str] = {}
    if not isinstance(env_map, dict):
        return non_secret_env, vaulted_env

    for k, v in env_map.items():
        if not isinstance(k, str) or not isinstance(v, str):
            raise ValueError("MCP env keys and values must be strings.")
        if VAULT_PLACEHOLDER_SEARCH_RE.search(v):

            def _sub_ref(match: re.Match[str], _key: str = k) -> str:
                ref = match.group(1)
                resolved = vault.get_secret(
                    ref,
                    server_name=server_name,
                    origin=origin,
                    require_scope=require_scope,
                    allow_bind_unscoped=allow_bind_unscoped,
                )
                if resolved is None:
                    raise ValueError(
                        f"Vault secret '{ref}' not found for environment variable '{_key}'."
                    )
                return resolved

            vaulted_env[k] = VAULT_PLACEHOLDER_SEARCH_RE.sub(_sub_ref, v)
        else:
            reason = _is_raw_secret_env_pair(k, v)
            if reason:
                raise ValueError(reason)
            non_secret_env[k] = v
    return non_secret_env, vaulted_env


def resolve_vault_placeholders_in_headers(
    headers_map: dict[str, str] | None,
    vault: MCPVaultManager,
    *,
    server_name: str | None = None,
    origin: str | None = None,
    require_scope: bool = False,
    allow_bind_unscoped: bool = False,
) -> dict[str, str]:
    """Resolves ${VAULT:<ref>} placeholders inside HTTP/SSE headers."""
    resolved_headers: dict[str, str] = {}
    if not isinstance(headers_map, dict):
        return resolved_headers
    for k, v in headers_map.items():
        if not isinstance(k, str) or not isinstance(v, str):
            raise ValueError("MCP header keys and values must be strings.")
        if VAULT_PLACEHOLDER_SEARCH_RE.search(v):

            def _sub_ref(match: re.Match[str], _key: str = k) -> str:
                ref = match.group(1)
                resolved = vault.get_secret(
                    ref,
                    server_name=server_name,
                    origin=origin,
                    require_scope=require_scope,
                    allow_bind_unscoped=allow_bind_unscoped,
                )
                if resolved is None:
                    raise ValueError(
                        f"Vault secret '{ref}' not found for header '{_key}'."
                    )
                return resolved

            resolved_headers[k] = VAULT_PLACEHOLDER_SEARCH_RE.sub(_sub_ref, v)
        else:
            resolved_headers[k] = v
    return resolved_headers


@dataclass
class ToolFirewallRecord:
    seq: int
    timestamp: float
    server: str
    tool: str
    risk: str
    allowed: bool
    reason: str
    tainted: bool
    duration_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ToolIndex:
    """Progressive Tool Discovery index to prevent context bloat on local & cloud LLMs.

    Exposes lightweight meta-operations:
      - `search_tools(query, server=None)`
      - `describe_tool(server, tool_name)`
      - `compact_index_prompt(max_chars=1200)`
    """

    def __init__(self, hub: Any) -> None:
        self._hub = hub

    def compact_index_prompt(
        self, max_chars: int = 1200, allowed_toolsets: Sequence[str] | None = None
    ) -> str:
        """Builds a compact (~20-40 token/server) catalog for LLM system prompts, optionally scoped by role toolsets."""
        servers = self._hub.get_live_clients()
        if not servers:
            return ""
        allowed_set = {
            str(x).strip().lower() for x in (allowed_toolsets or ()) if str(x).strip()
        }
        lines: list[str] = [
            "Connected MCP Capability Servers (use pai_search_tools / pai_describe_tool before calling):"
        ]
        total = len(lines[0])
        added = 0
        for s_name, client in sorted(servers.items()):
            tools = list(client.available_tools.values())
            if allowed_set:
                tools = [
                    t
                    for t in tools
                    if (t.toolset or "default").lower() in allowed_set
                    or t.toolset == "default"
                ]
                if not tools:
                    continue
            toolsets = sorted({t.toolset for t in tools if t.toolset})
            sample_names = [t.name for t in tools[:5]]
            mode_tags = []
            if client.policy.read_only:
                mode_tags.append("read-only")
            if client.policy.lockdown_mode:
                mode_tags.append("lockdown")
            tag_str = f" [{','.join(mode_tags)}]" if mode_tags else ""
            row = (
                f"- {s_name}{tag_str}: {len(tools)} tools "
                f"(toolsets={','.join(toolsets) or 'default'}; e.g. {', '.join(sample_names)})"
            )
            if total + len(row) + 1 > max_chars:
                lines.append("... (more servers available via pai_search_tools)")
                break
            lines.append(row)
            total += len(row) + 1
            added += 1
        return "\n".join(lines) if added > 0 else ""

    def search_tools(
        self,
        query: str = "",
        server: str | None = None,
        limit: int = 10,
        allowed_toolsets: Sequence[str] | None = None,
        include_schema: bool = False,
        include_disabled: bool = False,
    ) -> list[dict[str, Any]]:
        """Searches connected MCP servers cleanly returning concise descriptors (or full schemas for inspector)."""
        tokens = [tok for tok in re.findall(r"[a-zA-Z0-9_]{2,}", (query or "").lower())]
        allowed_set = {
            str(x).strip().lower() for x in (allowed_toolsets or ()) if str(x).strip()
        }
        matches: list[tuple[int, dict[str, Any]]] = []
        clients = self._hub.get_live_clients()
        for s_name, client in clients.items():
            if server and s_name != server:
                continue
            source_tools = (
                (getattr(client, "discovered_tools", None) or client.available_tools)
                if include_disabled
                else client.available_tools
            )
            for t in source_tools.values():
                if (
                    allowed_set
                    and (t.toolset or "default").lower() not in allowed_set
                    and t.toolset != "default"
                ):
                    continue
                hay = f"{s_name} {t.toolset} {t.name} {t.description}".lower()
                score = (
                    sum(
                        2 if tok in t.name.lower() else 1
                        for tok in tokens
                        if tok in hay
                    )
                    if tokens
                    else 1
                )
                if score > 0:
                    entry: dict[str, Any] = {
                        "server": s_name,
                        "tool": t.name,
                        "toolset": t.toolset,
                        "risk": t.risk.name,
                        "description": t.description
                        if include_schema
                        else t.description[:160],
                    }
                    if include_schema:
                        schema = (
                            t.input_schema
                            if isinstance(t.input_schema, dict)
                            else {"type": "object", "properties": {}}
                        )
                        entry["input_schema"] = schema
                        entry["inputSchema"] = schema
                        entry["read_only_policy"] = client.policy.read_only
                        entry["lockdown_policy"] = client.policy.lockdown_mode
                    if include_disabled:
                        permitted = bool(client._tool_permitted_by_policy(t))
                        entry["enabled"] = permitted
                        entry["excluded"] = bool(
                            client.policy.excluded_tools
                            and t.name in client.policy.excluded_tools
                        )
                        entry["blocked_by_read_only"] = bool(
                            client.policy.read_only and t.risk != Risk.READ
                        )
                        entry["blocked_by_allowlist"] = bool(
                            client.policy.allowed_tools
                            and t.name not in client.policy.allowed_tools
                        )
                    matches.append((score, entry))
        matches.sort(key=lambda pair: (-pair[0], pair[1]["server"], pair[1]["tool"]))
        max_cap = 100 if include_schema else 30
        return [item for _, item in matches[: max(1, min(limit, max_cap))]]

    def to_openai_function_tools(
        self,
        server: str | None = None,
        allowed_toolsets: Sequence[str] | None = None,
        limit: int = 24,
    ) -> list[dict[str, Any]]:
        """Converts connected MCP tools into bounded OpenAI-compatible function-calling schemas."""
        allowed_set = {
            str(x).strip().lower() for x in (allowed_toolsets or ()) if str(x).strip()
        }
        out: list[dict[str, Any]] = []
        for s_name, client in sorted(self._hub.get_live_clients().items()):
            if server and s_name != server:
                continue
            for t in client.available_tools.values():
                if (
                    allowed_set
                    and (t.toolset or "default").lower() not in allowed_set
                    and t.toolset != "default"
                ):
                    continue
                schema = (
                    t.input_schema
                    if isinstance(t.input_schema, dict)
                    else {"type": "object", "properties": {}}
                )
                out.append(
                    {
                        "type": "function",
                        "function": {
                            "name": f"{s_name}__{t.name}",
                            "description": (t.description or "")[:300],
                            "parameters": schema,
                        },
                    }
                )
                if len(out) >= limit:
                    return out
        return out

    def describe_tool(self, server: str, tool_name: str) -> dict[str, Any] | None:
        """Hydrates the full JSON inputSchema for one tool on demand."""
        client = self._hub.get_live_clients().get(server)
        if not client:
            return None
        t = client.available_tools.get(tool_name)
        if not t:
            return None
        return {
            "server": server,
            "tool": t.name,
            "toolset": t.toolset,
            "risk": t.risk.name,
            "read_only_policy": client.policy.read_only,
            "lockdown_policy": client.policy.lockdown_mode,
            "description": t.description,
            "inputSchema": t.input_schema,
        }
