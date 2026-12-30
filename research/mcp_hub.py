"""Live MCP Hub Lifecycle, Vaulted Credentials, Curated Registry & Progressive Tool Discovery.

Implements:
  - BUILTIN_MCP_REGISTRY_CATALOG (GitHub MCP Server, Official MCP Reference Servers, Windows-MCP)
  - MCPVaultManager (DPAPI at-rest encrypted tokens in ~/.pai/mcp_vault.json, zero plaintext leaks)
  - MCPHubManager (lifecycle, live connect/disconnect, health checks, GitHub toolsets/read-only/lockdown)
  - Progressive ToolIndex (search_tools -> describe_tool -> call_tool to eliminate context bloat)
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

if __package__ == "research":
    from research import credential_store, ingest, mcp_client
    from research.capabilities import Risk, ToolRequest
else:
    from research import credential_store, ingest, mcp_client
    from research.capabilities import Risk, ToolRequest


_VALID_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,127}$")
_SECRET_HEADER_KEY_RE = re.compile(
    r"^(?:authorization|proxy-authorization|x-api-key|api-key|x-auth-token|x-access-token|cookie)$",
    re.IGNORECASE | re.ASCII,
)


def is_secret_env_pair(key: str, value: str) -> bool:
    """Returns True when an env key or value matches HUGUR secret patterns."""
    k = str(key or "").strip()
    v = str(value or "")
    if not k:
        return False
    if mcp_client._BLOCKED_ENV_KEY_RE.match(k):
        return True
    if v and (
        ingest.scan_secret_content(v) is not None
        or ingest.scan_secret_content(f"{k}={v}", file_path=".env") is not None
    ):
        return True
    return False


def split_mcp_env_secrets(
    env: dict[str, Any] | None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Splits an env mapping into validated non-secret pairs and secret pairs for DPAPI vaulting."""
    if env is None:
        return {}, {}
    if not isinstance(env, dict):
        raise ValueError("MCP env must be a JSON object of key/value pairs.")
    safe_env: dict[str, str] = {}
    secret_env: dict[str, str] = {}
    for raw_k, raw_v in env.items():
        if not isinstance(raw_k, str):
            raise ValueError("MCP environment variable keys must be strings.")
        k = raw_k.strip()
        if (
            not k
            or "=" in k
            or any(c in k for c in ("\x00", "\r", "\n"))
            or not _VALID_ENV_KEY_RE.match(k)
        ):
            raise ValueError(f"Invalid MCP environment variable name: '{raw_k}'")
        if raw_v is None:
            continue
        if not isinstance(raw_v, (str, int, float, bool)):
            raise ValueError(
                f"MCP environment value for '{k}' must be a scalar string."
            )
        v = str(raw_v)
        if any(c in v for c in ("\x00", "\r", "\n")):
            raise ValueError(
                f"Invalid control characters in MCP environment value for '{k}'"
            )
        if is_secret_env_pair(k, v):
            secret_env[k] = v
        else:
            safe_env[k] = v
    # Verify non-secret env passes build_safe_mcp_env defense-in-depth checks
    if safe_env:
        mcp_client.build_safe_mcp_env(safe_env)
    return safe_env, secret_env


def is_secret_header_pair(key: str, value: str) -> bool:
    """Returns True when an HTTP header key or value carries secret/auth material."""
    k = str(key or "").strip()
    v = str(value or "")
    if not k:
        return False
    if _SECRET_HEADER_KEY_RE.match(k) or mcp_client._BLOCKED_ENV_KEY_RE.match(
        k.replace("-", "_")
    ):
        return True
    if v and ingest.scan_secret_content(v) is not None:
        return True
    return False


def split_mcp_header_secrets(
    headers: dict[str, Any] | None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Splits HTTP headers into safe non-secret headers and secret headers for DPAPI vaulting."""
    if headers is None:
        return {}, {}
    if not isinstance(headers, dict):
        raise ValueError("MCP headers must be a JSON object.")
    safe_headers: dict[str, str] = {}
    secret_headers: dict[str, str] = {}
    for raw_k, raw_v in headers.items():
        k = str(raw_k or "").strip()
        if not k or any(c in k for c in ("\x00", "\r", "\n", ":")):
            raise ValueError(f"Invalid HTTP header name: '{raw_k}'")
        v = str(raw_v if raw_v is not None else "")
        if any(c in v for c in ("\x00", "\r", "\n")):
            raise ValueError(f"Invalid HTTP header value for '{k}'")
        if is_secret_header_pair(k, v):
            secret_headers[k] = v
        else:
            safe_headers[k] = v
    return safe_headers, secret_headers


def _join_command_tokens(tokens: Sequence[str]) -> str:
    """Joins validated command tokens into a command string that round-trips through parse_mcp_command_string."""
    if os.name == "nt":
        return subprocess.list2cmdline(list(tokens))
    return shlex.join(list(tokens))


def parse_mcp_json_config(
    payload: Any, allow_unpinned: bool = True
) -> list[dict[str, Any]]:
    """Parses a standard Claude Desktop / Cursor / LM Studio mcp.json payload.

    Returns a list of normalized server dicts (each containing validation status,
    validated command/url, safe_env, secret_env, safe_headers, secret_headers,
    and any validation error without spawning or mutating persistent config).
    """
    if isinstance(payload, str):
        raw_text = payload.strip()
        if not raw_text:
            raise ValueError("mcp.json payload is empty.")
        try:
            obj = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"Invalid JSON syntax: {exc.msg} (line {exc.lineno}, col {exc.colno})"
            ) from exc
    elif isinstance(payload, dict):
        obj = payload
    else:
        raise ValueError("mcp.json payload must be a JSON string or object.")

    if not isinstance(obj, dict):
        raise ValueError("mcp.json root must be a JSON object.")

    servers_map = (
        obj.get("mcpServers") if isinstance(obj.get("mcpServers"), dict) else None
    )
    if servers_map is None:
        raise ValueError('mcp.json must contain a top-level "mcpServers" object.')
    if len(servers_map) == 0:
        raise ValueError('"mcpServers" does not contain any server definitions.')
    if len(servers_map) > 25:
        raise ValueError(
            "Too many MCP servers in a single mcp.json import (maximum 25)."
        )

    parsed_entries: list[dict[str, Any]] = []
    for raw_name, raw_cfg in servers_map.items():
        name = str(raw_name or "").strip()
        if not name or any(c in name for c in ("\x00", "\r", "\n")):
            parsed_entries.append(
                {
                    "name": name or "(unnamed)",
                    "valid": False,
                    "error": "Server name must be a non-empty single-line string.",
                }
            )
            continue
        if not isinstance(raw_cfg, dict):
            parsed_entries.append(
                {
                    "name": name,
                    "valid": False,
                    "error": "Server entry must be a JSON object.",
                }
            )
            continue

        raw_url = str(
            raw_cfg.get("url")
            or raw_cfg.get("serverUrl")
            or raw_cfg.get("httpUrl")
            or ""
        ).strip()
        raw_cmd = raw_cfg.get("command")
        raw_args = raw_cfg.get("args")
        explicit_transport = (
            str(raw_cfg.get("transport") or raw_cfg.get("type") or "").strip().lower()
        )

        is_http = bool(raw_url) or explicit_transport in (
            "http",
            "sse",
            "streamable_http",
            "streamable-http",
        )
        try:
            if is_http:
                endpoint_url = raw_url or (
                    str(raw_cmd or "").strip() if isinstance(raw_cmd, str) else ""
                )
                if not endpoint_url:
                    raise ValueError("HTTP/SSE MCP server requires a non-empty 'url'.")
                is_loopback = mcp_client._is_loopback_http_url(endpoint_url)
                mcp_client.validate_mcp_http_url(
                    endpoint_url,
                    allow_private=is_loopback,
                    allow_loopback=is_loopback,
                )
                safe_headers, secret_headers = split_mcp_header_secrets(
                    raw_cfg.get("headers")
                )
                safe_env, secret_env = split_mcp_env_secrets(raw_cfg.get("env"))
                parsed_entries.append(
                    {
                        "name": name,
                        "valid": True,
                        "transport": "sse",
                        "command": endpoint_url,
                        "description": str(
                            raw_cfg.get("description")
                            or f"Imported HTTP/SSE MCP server ({name})"
                        ).strip(),
                        "toolsets": [
                            str(x).strip()
                            for x in (raw_cfg.get("toolsets") or [])
                            if str(x).strip()
                        ],
                        "read_only": bool(raw_cfg.get("read_only", False)),
                        "lockdown_mode": bool(raw_cfg.get("lockdown_mode", True)),
                        "env": safe_env,
                        "secret_env": secret_env,
                        "headers": safe_headers,
                        "secret_headers": secret_headers,
                        "allow_loopback": is_loopback,
                        "error": "",
                    }
                )
            else:
                if not isinstance(raw_cmd, str) or not raw_cmd.strip():
                    raise ValueError(
                        "STDIO MCP server requires a non-empty 'command' string."
                    )
                if raw_args is not None:
                    if not isinstance(raw_args, list) or not all(
                        isinstance(a, str) for a in raw_args
                    ):
                        raise ValueError("STDIO MCP 'args' must be a list of strings.")
                    tokens = mcp_client.validate_mcp_command(
                        [raw_cmd.strip(), *raw_args], allow_unpinned=allow_unpinned
                    )
                    cmd_str = _join_command_tokens(tokens)
                    # Also validate through parse_mcp_command_string to enforce exact bridge parity
                    mcp_client.parse_mcp_command_string(
                        cmd_str, allow_unpinned=allow_unpinned
                    )
                else:
                    cmd_str = raw_cmd.strip()
                    mcp_client.parse_mcp_command_string(
                        cmd_str, allow_unpinned=allow_unpinned
                    )
                safe_env, secret_env = split_mcp_env_secrets(raw_cfg.get("env"))
                parsed_entries.append(
                    {
                        "name": name,
                        "valid": True,
                        "transport": "stdio",
                        "command": cmd_str,
                        "description": str(
                            raw_cfg.get("description")
                            or f"Imported STDIO MCP server ({name})"
                        ).strip(),
                        "toolsets": [
                            str(x).strip()
                            for x in (raw_cfg.get("toolsets") or [])
                            if str(x).strip()
                        ],
                        "read_only": bool(raw_cfg.get("read_only", False)),
                        "lockdown_mode": bool(raw_cfg.get("lockdown_mode", True)),
                        "env": safe_env,
                        "secret_env": secret_env,
                        "headers": {},
                        "secret_headers": {},
                        "error": "",
                    }
                )
        except Exception as exc:
            parsed_entries.append(
                {
                    "name": name,
                    "valid": False,
                    "transport": "sse" if is_http else "stdio",
                    "command": raw_url if is_http else (str(raw_cmd or "")),
                    "error": str(exc),
                }
            )
    return parsed_entries


BUILTIN_MCP_REGISTRY_CATALOG: list[dict[str, Any]] = [
    {
        "id": "github-mcp-official",
        "name": "github-mcp",
        "title": "GitHub Official MCP Server",
        "source": "github/github-mcp-server",
        "github_url": "https://github.com/github/github-mcp-server",
        "github_stars": 34993,
        "curated_repo": True,
        "transport": "stdio",
        "command": "github-mcp-server stdio",
        "remote_url": "https://api.githubcopilot.com/mcp/",
        "toolsets": ["context", "repos", "issues", "pull_requests", "actions"],
        "supports_read_only": True,
        "supports_lockdown": True,
        "requires_secret_ref": "github_token",
        "secret_env_var": "GITHUB_PERSONAL_ACCESS_TOKEN",
        "trust_tier": "Official",
        "description": "Official GitHub MCP Server: repositories, issues, PRs, code search, and Actions with Read-Only & Lockdown guardrails.",
    },
    {
        "id": "context7-mcp",
        "name": "context7-docs",
        "title": "Upstash Context7 Live Docs MCP",
        "source": "upstash/context7",
        "github_url": "https://github.com/upstash/context7",
        "github_stars": 65929,
        "curated_repo": True,
        "transport": "stdio",
        "command": "npx -y @upstash/context7-mcp",
        "toolsets": ["docs", "libraries"],
        "supports_read_only": True,
        "supports_lockdown": True,
        "trust_tier": "Verified",
        "description": "Pulls live, version-specific documentation and code examples for libraries directly into prompts (prevents stale API hallucinations).",
    },
    {
        "id": "playwright-mcp",
        "name": "playwright-browser",
        "title": "Microsoft Playwright MCP",
        "source": "microsoft/playwright-mcp",
        "github_url": "https://github.com/microsoft/playwright-mcp",
        "github_stars": 40558,
        "curated_repo": True,
        "transport": "stdio",
        "command": "npx -y @playwright/mcp@latest",
        "toolsets": ["browser", "accessibility_tree", "e2e"],
        "supports_read_only": False,
        "supports_lockdown": True,
        "trust_tier": "Official",
        "description": "Official Microsoft browser automation MCP operating via fast structured accessibility snapshots instead of vision-only scraping.",
    },
    {
        "id": "chrome-devtools-mcp",
        "name": "chrome-devtools",
        "title": "Chrome DevTools MCP",
        "source": "ChromeDevTools/chrome-devtools-mcp",
        "github_url": "https://github.com/ChromeDevTools/chrome-devtools-mcp",
        "github_stars": 60868,
        "curated_repo": True,
        "transport": "stdio",
        "command": "npx -y chrome-devtools-mcp@latest",
        "toolsets": ["devtools", "network", "dom", "performance"],
        "supports_read_only": True,
        "supports_lockdown": True,
        "trust_tier": "Official",
        "description": "Official Chrome DevTools protocol MCP for live browser debugging, DOM inspection, console traces, and Core Web Vitals profiling.",
    },
    {
        "id": "markitdown-mcp",
        "name": "markitdown-docs",
        "title": "Microsoft MarkItDown MCP",
        "source": "microsoft/markitdown",
        "github_url": "https://github.com/microsoft/markitdown",
        "github_stars": 199900,
        "curated_repo": True,
        "transport": "stdio",
        "command": "uvx markitdown-mcp",
        "toolsets": ["documents", "pdf", "office"],
        "supports_read_only": True,
        "supports_lockdown": False,
        "trust_tier": "Official",
        "description": "Microsoft document-to-Markdown MCP server converting PDF, Word, Excel, PowerPoint, and HTML cleanly locally.",
    },
    {
        "id": "serena-mcp",
        "name": "serena-code-ide",
        "title": "Serena Semantic Coding MCP",
        "source": "oraios/serena",
        "github_url": "https://github.com/oraios/serena",
        "github_stars": 31986,
        "curated_repo": True,
        "transport": "stdio",
        "command": "uvx --from git+https://github.com/oraios/serena serena start-mcp-server",
        "toolsets": ["lsp", "symbols", "code_edit"],
        "supports_read_only": True,
        "supports_lockdown": False,
        "trust_tier": "Verified",
        "description": "Semantic symbol-level code retrieval and LSP refactoring toolkit built specifically for AI coding agents.",
    },
    {
        "id": "filesystem-mcp",
        "name": "filesystem-mcp",
        "title": "Sandboxed Filesystem MCP",
        "source": "modelcontextprotocol/servers",
        "github_url": "https://github.com/modelcontextprotocol/servers",
        "github_stars": 92555,
        "curated_repo": True,
        "transport": "stdio",
        "command": "npx @modelcontextprotocol/server-filesystem@2025.3.28 ./",
        "toolsets": ["files"],
        "supports_read_only": True,
        "supports_lockdown": False,
        "trust_tier": "Reference",
        "description": "Official MCP reference server to read, inspect, and edit workspace files constrained within allowlisted directories.",
    },
    {
        "id": "memory-graph-mcp",
        "name": "memory-graph",
        "title": "Knowledge Graph Memory MCP",
        "source": "modelcontextprotocol/servers",
        "github_url": "https://github.com/modelcontextprotocol/servers",
        "github_stars": 92555,
        "curated_repo": True,
        "transport": "stdio",
        "command": "npx @modelcontextprotocol/server-memory@2025.3.28",
        "toolsets": ["knowledge_graph"],
        "supports_read_only": True,
        "supports_lockdown": False,
        "trust_tier": "Reference",
        "description": "Persistent entity-relation knowledge graph bridging across multi-turn Chat & Cowork sessions.",
    },
    {
        "id": "git-mcp",
        "name": "git-tools",
        "title": "Git Repository Inspector MCP",
        "source": "modelcontextprotocol/servers",
        "github_url": "https://github.com/modelcontextprotocol/servers",
        "github_stars": 92555,
        "curated_repo": True,
        "transport": "stdio",
        "command": "uvx mcp-server-git",
        "toolsets": ["git"],
        "supports_read_only": True,
        "supports_lockdown": False,
        "trust_tier": "Reference",
        "description": "Official MCP reference server to inspect git status, diffs, branch history, and staged commits locally.",
    },
    {
        "id": "fetch-mcp",
        "name": "web-fetch",
        "title": "Clean Web Fetch MCP",
        "source": "modelcontextprotocol/servers",
        "github_url": "https://github.com/modelcontextprotocol/servers",
        "github_stars": 92555,
        "curated_repo": True,
        "transport": "stdio",
        "command": "uvx mcp-server-fetch",
        "toolsets": ["web"],
        "supports_read_only": True,
        "supports_lockdown": True,
        "trust_tier": "Reference",
        "description": "Fetch web pages and APIs cleanly converted to LLM-ready Markdown (air-gap gated).",
    },
    {
        "id": "sequential-thinking-mcp",
        "name": "sequential-thinking",
        "title": "Sequential Thinking MCP",
        "source": "modelcontextprotocol/servers",
        "github_url": "https://github.com/modelcontextprotocol/servers",
        "github_stars": 92555,
        "curated_repo": True,
        "transport": "stdio",
        "command": "npx @modelcontextprotocol/server-sequential-thinking@2025.3.28",
        "toolsets": ["reasoning"],
        "supports_read_only": True,
        "supports_lockdown": False,
        "trust_tier": "Reference",
        "description": "Structured branching and revision problem-solving complement to HUGUR CRASH/ThoughtGraph.",
    },
    {
        "id": "firecrawl-mcp",
        "name": "firecrawl-web",
        "title": "Firecrawl Web Context MCP",
        "source": "firecrawl/firecrawl-mcp-server",
        "github_url": "https://github.com/firecrawl/firecrawl-mcp-server",
        "github_stars": 7996,
        "curated_repo": True,
        "transport": "stdio",
        "command": "npx -y firecrawl-mcp",
        "toolsets": ["scrape", "crawl", "extract"],
        "supports_read_only": True,
        "supports_lockdown": True,
        "requires_secret_ref": "firecrawl_api_key",
        "secret_env_var": "FIRECRAWL_API_KEY",
        "trust_tier": "Verified",
        "description": "Official Firecrawl MCP server for structured web crawling, extraction, and clean LLM markdown scraping.",
    },
    {
        "id": "tavily-mcp",
        "name": "tavily-search",
        "title": "Tavily Real-Time Search MCP",
        "source": "tavily-ai/tavily-mcp",
        "github_url": "https://github.com/tavily-ai/tavily-mcp",
        "github_stars": 2512,
        "curated_repo": True,
        "transport": "stdio",
        "command": "npx -y tavily-mcp@latest",
        "toolsets": ["search", "extract"],
        "supports_read_only": True,
        "supports_lockdown": True,
        "requires_secret_ref": "tavily_api_key",
        "secret_env_var": "TAVILY_API_KEY",
        "trust_tier": "Verified",
        "description": "Verified Tavily real-time web search and content extraction MCP server (requires TAVILY_API_KEY in DPAPI Vault).",
    },
    {
        "id": "deepwiki-mcp",
        "name": "deepwiki-docs",
        "title": "DeepWiki Public Repo Q&A MCP",
        "source": "devin/deepwiki-mcp",
        "github_url": "https://docs.devin.ai/work-with-devin/deepwiki-mcp",
        "github_stars": 0,
        "curated_repo": True,
        "transport": "sse",
        "command": "https://mcp.deepwiki.com/mcp",
        "remote_url": "https://mcp.deepwiki.com/mcp",
        "toolsets": ["docs", "deepwiki", "repos"],
        "supports_read_only": True,
        "supports_lockdown": True,
        "trust_tier": "Verified",
        "description": "Streamable HTTP MCP server answering architectural and code questions across public GitHub repositories (air-gap gated, no key required).",
    },
    {
        "id": "excaliflow-mcp",
        "name": "excaliflow-diagrams",
        "title": "ExcaliFlow Animated Diagrams MCP",
        "source": "Shubhamsaboo/awesome-llm-apps",
        "github_url": "https://github.com/Shubhamsaboo/awesome-llm-apps/tree/main/advanced_llm_apps/excaliflow",
        "github_stars": 0,
        "curated_repo": True,
        "transport": "stdio",
        "command": "npx -y @excaliflow/mcp-app",
        "toolsets": ["diagrams", "ui"],
        "supports_read_only": True,
        "supports_lockdown": False,
        "trust_tier": "Curated",
        "description": "Hand-drawn system architecture diagrams with live animated flows for MCP Apps-compatible clients.",
    },
    {
        "id": "pai-windows-mcp",
        "name": "pai-windows-desktop",
        "title": "HUGUR Built-in Windows UIA MCP",
        "source": "pai/windows_mcp_server",
        "github_url": "https://github.com/hirushasuhan/Project-HUGUR",
        "github_stars": 0,
        "curated_repo": True,
        "transport": "stdio",
        "command": f"{sys.executable} -m windows_mcp_server",
        "toolsets": ["uia", "desktop", "clipboard"],
        "supports_read_only": True,
        "supports_lockdown": True,
        "trust_tier": "Native",
        "description": "Native HUGUR Windows UI Automation, screenshot, click, type, and app-launch MCP server.",
    },
]


def _clean_vault_ref_name(ref_name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_\-:.]", "_", (ref_name or "").strip())


def normalize_mcp_origin(url: str) -> str:
    """Normalizes an HTTP/SSE MCP endpoint URL to canonical 'scheme://host[:port]'."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlsplit(raw)
    except Exception:
        return ""
    scheme = (parsed.scheme or "").strip().lower()
    if scheme not in ("http", "https"):
        return ""
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return ""
    try:
        port = parsed.port
    except ValueError:
        return ""
    default_port = 80 if scheme == "http" else 443
    formatted_host = f"[{host}]" if ":" in host else host
    if port is None or port == default_port:
        return f"{scheme}://{formatted_host}"
    return f"{scheme}://{formatted_host}:{port}"


def _normalize_allowed_servers(servers: Sequence[str] | None) -> list[str]:
    if not servers:
        return []
    seen = set()
    out: list[str] = []
    for raw in servers:
        name = str(raw or "").strip()
        if not name:
            continue
        key = name.lower()
        if key not in seen:
            seen.add(key)
            out.append(name)
    return out


def _normalize_allowed_origins(origins: Sequence[str] | None) -> list[str]:
    if not origins:
        return []
    seen = set()
    out: list[str] = []
    for raw in origins:
        norm = normalize_mcp_origin(str(raw or ""))
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def _builtin_vault_scope_for_ref(ref_name: str) -> tuple[list[str], list[str]]:
    """Derives default (allowed_servers, allowed_origins) from BUILTIN_MCP_REGISTRY_CATALOG."""
    clean_ref = _clean_vault_ref_name(ref_name)
    if not clean_ref:
        return [], []
    servers: list[str] = []
    origins: list[str] = []
    for item in BUILTIN_MCP_REGISTRY_CATALOG:
        req_ref = _clean_vault_ref_name(str(item.get("requires_secret_ref") or ""))
        if req_ref and req_ref.lower() == clean_ref.lower():
            srv_name = str(item.get("name") or "").strip()
            if srv_name:
                servers.append(srv_name)
            remote_url = str(item.get("remote_url") or "").strip()
            if remote_url:
                origins.append(remote_url)
            transport = str(item.get("transport") or "stdio").strip().lower()
            cmd = str(item.get("command") or "").strip()
            if transport in ("http", "sse", "streamable_http") and cmd:
                origins.append(cmd)
    return _normalize_allowed_servers(servers), _normalize_allowed_origins(origins)


def get_server_origin_from_config(cfg: dict[str, Any]) -> str | None:
    """Returns normalized HTTP/SSE origin for remote MCP server configs, or None for STDIO."""
    if not isinstance(cfg, dict):
        return None
    transport = str(cfg.get("transport") or "stdio").strip().lower()
    url_or_cmd = str(
        cfg.get("url")
        or cfg.get("serverUrl")
        or cfg.get("httpUrl")
        or cfg.get("command")
        or ""
    ).strip()
    if transport in (
        "http",
        "sse",
        "streamable_http",
        "streamable-http",
    ) or url_or_cmd.lower().startswith(("http://", "https://")):
        return normalize_mcp_origin(url_or_cmd)
    return None


def extract_vault_refs_from_server_config(cfg: dict[str, Any]) -> list[str]:
    """Collects all unique vault reference names referenced by an MCP server config."""
    if not isinstance(cfg, dict):
        return []
    refs: list[str] = []
    seen = set()

    def _add(raw_ref: Any) -> None:
        clean = _clean_vault_ref_name(str(raw_ref or ""))
        if clean and clean not in seen:
            seen.add(clean)
            refs.append(clean)

    _add(cfg.get("credential_ref"))
    for mapping_key in ("secret_env_refs", "secret_header_refs"):
        mapping = cfg.get(mapping_key)
        if isinstance(mapping, dict):
            for ref_id in mapping.values():
                _add(ref_id)
    for mapping_key in ("env", "headers"):
        mapping = cfg.get(mapping_key)
        if isinstance(mapping, dict):
            for val in mapping.values():
                if isinstance(val, str):
                    for match in VAULT_PLACEHOLDER_SEARCH_RE.finditer(val):
                        _add(match.group(1))
    return refs


class MCPVaultManager:
    """Stores MCP server bearer/PAT credentials encrypted with DPAPI (or 0o600 on POSIX),
    scoped to authorized server names and normalized HTTP/SSE origins.
    """

    def __init__(self, vault_path: Path | None = None) -> None:
        self.vault_path = vault_path or (Path.home() / ".pai" / "mcp_vault.json")
        self._lock = threading.Lock()

    def _load_raw(self) -> dict[str, Any]:
        if not self.vault_path.is_file():
            return {}
        try:
            data = json.loads(self.vault_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    @staticmethod
    def _parse_entry(raw_entry: Any) -> tuple[str, list[str], list[str], bool]:
        """Parses either a legacy flat protected string or a scoped metadata entry."""
        if isinstance(raw_entry, str):
            return raw_entry, [], [], False
        if isinstance(raw_entry, dict):
            blob = str(raw_entry.get("secret") or raw_entry.get("value") or "")
            servers = _normalize_allowed_servers(raw_entry.get("allowed_servers"))
            origins = _normalize_allowed_origins(raw_entry.get("allowed_origins"))
            return blob, servers, origins, bool(servers or origins)
        return "", [], [], False

    def set_secret(
        self,
        ref_name: str,
        plaintext_value: str,
        *,
        allowed_servers: Sequence[str] | None = None,
        allowed_origins: Sequence[str] | None = None,
    ) -> None:
        clean_ref = _clean_vault_ref_name(ref_name)
        if not clean_ref:
            raise ValueError("Vault credential reference name cannot be empty.")
        if not isinstance(plaintext_value, str) or not plaintext_value.strip():
            raise ValueError("Credential secret value cannot be empty.")
        protected = credential_store.protect_secret(plaintext_value.strip())
        with self._lock:
            cur = self._load_raw()
            if allowed_servers is None and allowed_origins is None:
                _, prev_servers, prev_origins, prev_scoped = self._parse_entry(
                    cur.get(clean_ref)
                )
                if prev_scoped:
                    final_servers, final_origins = prev_servers, prev_origins
                else:
                    final_servers, final_origins = _builtin_vault_scope_for_ref(
                        clean_ref
                    )
            else:
                final_servers = _normalize_allowed_servers(allowed_servers)
                final_origins = _normalize_allowed_origins(allowed_origins)

            cur[clean_ref] = {
                "secret": protected,
                "allowed_servers": final_servers,
                "allowed_origins": final_origins,
            }
            credential_store.write_secret_file(
                self.vault_path, json.dumps(cur, indent=2)
            )

    def get_secret_scope(self, ref_name: str) -> dict[str, Any] | None:
        clean_ref = _clean_vault_ref_name(ref_name)
        if not clean_ref:
            return None
        with self._lock:
            raw_entry = self._load_raw().get(clean_ref)
        if raw_entry is None:
            return None
        blob, servers, origins, has_explicit = self._parse_entry(raw_entry)
        if not blob:
            return None
        if not has_explicit:
            b_servers, b_origins = _builtin_vault_scope_for_ref(clean_ref)
            if b_servers or b_origins:
                servers, origins = b_servers, b_origins
        return {
            "allowed_servers": servers,
            "allowed_origins": origins,
            "has_scope": bool(servers or origins),
            "has_explicit_scope": has_explicit,
        }

    def bind_scope(
        self,
        ref_name: str,
        *,
        allowed_servers: Sequence[str] | None = None,
        allowed_origins: Sequence[str] | None = None,
        overwrite: bool = False,
    ) -> bool:
        clean_ref = _clean_vault_ref_name(ref_name)
        if not clean_ref:
            return False
        norm_servers = _normalize_allowed_servers(allowed_servers)
        norm_origins = _normalize_allowed_origins(allowed_origins)
        if not norm_servers and not norm_origins:
            return False
        with self._lock:
            cur = self._load_raw()
            raw_entry = cur.get(clean_ref)
            if raw_entry is None:
                return False
            blob, prev_servers, prev_origins, has_explicit = self._parse_entry(
                raw_entry
            )
            if not blob:
                return False
            if has_explicit and not overwrite:
                return False
            cur[clean_ref] = {
                "secret": blob,
                "allowed_servers": norm_servers,
                "allowed_origins": norm_origins,
            }
            credential_store.write_secret_file(
                self.vault_path, json.dumps(cur, indent=2)
            )
            return True

    def check_scope(
        self,
        ref_name: str,
        *,
        server_name: str | None = None,
        origin: str | None = None,
        require_scope: bool = True,
        allow_bind_unscoped: bool = False,
    ) -> bool:
        """Validates whether (server_name, origin) is authorized to resolve `ref_name`.

        Returns False if the reference does not exist in the vault.
        Raises PermissionError if the reference exists but is not authorized for the target.
        """
        clean_ref = _clean_vault_ref_name(ref_name)
        if not clean_ref:
            return False
        with self._lock:
            cur = self._load_raw()
            raw_entry = cur.get(clean_ref)
            if raw_entry is None:
                return False
            blob, servers, origins, has_explicit = self._parse_entry(raw_entry)
            if not blob:
                return False

            if not has_explicit:
                b_servers, b_origins = _builtin_vault_scope_for_ref(clean_ref)
                if b_servers or b_origins:
                    servers, origins = b_servers, b_origins

            norm_server = str(server_name or "").strip()
            norm_origin = normalize_mcp_origin(origin) if origin is not None else ""
            has_target_origin = origin is not None

            if not servers and not origins:
                if allow_bind_unscoped and norm_server:
                    bound_servers = _normalize_allowed_servers([norm_server])
                    bound_origins = (
                        _normalize_allowed_origins([norm_origin]) if norm_origin else []
                    )
                    cur[clean_ref] = {
                        "secret": blob,
                        "allowed_servers": bound_servers,
                        "allowed_origins": bound_origins,
                    }
                    credential_store.write_secret_file(
                        self.vault_path, json.dumps(cur, indent=2)
                    )
                    return True
                if require_scope:
                    raise PermissionError(
                        f"Vault secret '{clean_ref}' is not scoped to MCP server "
                        f"'{norm_server or '<unknown>'}' and cannot be resolved."
                    )
                return True

        if servers:
            allowed_server_keys = {s.lower() for s in servers}
            if not norm_server or norm_server.lower() not in allowed_server_keys:
                raise PermissionError(
                    f"Vault secret '{clean_ref}' is not authorized for MCP server "
                    f"'{norm_server or '<unknown>'}'."
                )

        if has_target_origin:
            if not norm_origin:
                raise PermissionError(
                    f"Vault secret '{clean_ref}' cannot be resolved for an invalid endpoint origin."
                )
            if origins:
                if norm_origin not in origins:
                    raise PermissionError(
                        f"Vault secret '{clean_ref}' is not authorized for origin '{norm_origin}'."
                    )
            else:
                raise PermissionError(
                    f"Vault secret '{clean_ref}' has no authorized HTTP/SSE origin and "
                    f"cannot be sent to '{norm_origin}'."
                )
        elif origins and not servers:
            raise PermissionError(
                f"Vault secret '{clean_ref}' is scoped to HTTP/SSE origins only and "
                f"cannot be resolved by STDIO server '{norm_server or '<unknown>'}'."
            )

        return True

    def get_secret(
        self,
        ref_name: str,
        *,
        server_name: str | None = None,
        origin: str | None = None,
        require_scope: bool = False,
        allow_bind_unscoped: bool = False,
    ) -> str | None:
        clean_ref = _clean_vault_ref_name(ref_name)
        if not clean_ref:
            return None
        if server_name is not None or origin is not None or require_scope:
            exists = self.check_scope(
                clean_ref,
                server_name=server_name,
                origin=origin,
                require_scope=require_scope,
                allow_bind_unscoped=allow_bind_unscoped,
            )
            if not exists:
                return None
        with self._lock:
            raw_entry = self._load_raw().get(clean_ref)
        blob, _, _, _ = self._parse_entry(raw_entry)
        if not blob:
            return None
        try:
            return credential_store.unprotect_secret(str(blob))
        except Exception:
            return None

    def delete_secret(self, ref_name: str) -> bool:
        clean_ref = _clean_vault_ref_name(ref_name)
        with self._lock:
            cur = self._load_raw()
            if clean_ref not in cur:
                return False
            del cur[clean_ref]
            credential_store.write_secret_file(
                self.vault_path, json.dumps(cur, indent=2)
            )
            return True

    def list_refs(self) -> list[str]:
        with self._lock:
            return sorted(self._load_raw().keys())


VAULT_PLACEHOLDER_RE = re.compile(r"^\$\{VAULT:([a-zA-Z0-9_\-:.]+)\}$")
VAULT_PLACEHOLDER_SEARCH_RE = re.compile(r"\$\{VAULT:([a-zA-Z0-9_\-:.]+)\}")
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

    def __init__(self, hub: MCPHubManager) -> None:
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
                try:
                    old_client.close()
                except Exception:
                    pass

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
                try:
                    transport.close()
                except Exception:
                    pass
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
            try:
                old.close()
            except Exception:
                pass
        if reg_old is not None and reg_old is not old:
            try:
                reg_old.close()
            except Exception:
                pass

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
                try:
                    old_client.close()
                except Exception:
                    pass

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
