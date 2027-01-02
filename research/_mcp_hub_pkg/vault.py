"""Internal vault submodule for research.mcp_hub."""

from __future__ import annotations

import json
import re
import threading
import urllib.parse
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from research import credential_store
from research._mcp_hub_pkg.catalog import BUILTIN_MCP_REGISTRY_CATALOG

VAULT_PLACEHOLDER_RE = re.compile(r"^\$\{VAULT:([a-zA-Z0-9_\-:.]+)\}$")
VAULT_PLACEHOLDER_SEARCH_RE = re.compile(r"\$\{VAULT:([a-zA-Z0-9_\-:.]+)\}")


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
