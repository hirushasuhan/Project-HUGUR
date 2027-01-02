"""Internal catalog submodule for research.mcp_hub."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Sequence
from typing import Any

from research import ingest, mcp_client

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
