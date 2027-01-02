"""MCP Hub Manager, Credential Vault, Tool Firewall, and Config Sync facade.

Delegates implementation to cohesive internal submodules under ``research._mcp_hub_pkg``
while preserving full public and internal symbol compatibility on ``research.mcp_hub``.
"""

from __future__ import annotations

import concurrent as concurrent
import concurrent.futures  # noqa: F401
import json as json
import os as os
import re as re
import shlex as shlex
import subprocess as subprocess
import sys as sys
import threading as threading
import time as time
import urllib as urllib
import urllib.parse  # noqa: F401
from collections.abc import Callable as Callable
from collections.abc import Sequence as Sequence
from dataclasses import asdict as asdict
from dataclasses import dataclass as dataclass
from pathlib import Path as Path
from typing import Any as Any

from research import credential_store as credential_store
from research import ingest as ingest
from research import mcp_client as mcp_client
from research._facade_utils import (
    enable_facade_patch_propagation as _enable_facade_sync,
)
from research._mcp_hub_pkg import (
    catalog as _mh_catalog,
)
from research._mcp_hub_pkg import (
    config_sync as _mh_config_sync,
)
from research._mcp_hub_pkg import (
    manager as _mh_manager,
)
from research._mcp_hub_pkg import (
    vault as _mh_vault,
)
from research._mcp_hub_pkg.catalog import (
    _SECRET_HEADER_KEY_RE as _SECRET_HEADER_KEY_RE,
)
from research._mcp_hub_pkg.catalog import (
    _VALID_ENV_KEY_RE as _VALID_ENV_KEY_RE,
)
from research._mcp_hub_pkg.catalog import (
    BUILTIN_MCP_REGISTRY_CATALOG as BUILTIN_MCP_REGISTRY_CATALOG,
)
from research._mcp_hub_pkg.catalog import (
    _join_command_tokens as _join_command_tokens,
)
from research._mcp_hub_pkg.catalog import (
    is_secret_env_pair as is_secret_env_pair,
)
from research._mcp_hub_pkg.catalog import (
    is_secret_header_pair as is_secret_header_pair,
)
from research._mcp_hub_pkg.catalog import (
    parse_mcp_json_config as parse_mcp_json_config,
)
from research._mcp_hub_pkg.catalog import (
    split_mcp_env_secrets as split_mcp_env_secrets,
)
from research._mcp_hub_pkg.catalog import (
    split_mcp_header_secrets as split_mcp_header_secrets,
)
from research._mcp_hub_pkg.config_sync import (
    _SENSITIVE_HEADER_KEY_RE as _SENSITIVE_HEADER_KEY_RE,
)
from research._mcp_hub_pkg.config_sync import (
    ToolFirewallRecord as ToolFirewallRecord,
)
from research._mcp_hub_pkg.config_sync import (
    ToolIndex as ToolIndex,
)
from research._mcp_hub_pkg.config_sync import (
    _format_command_string as _format_command_string,
)
from research._mcp_hub_pkg.config_sync import (
    _is_raw_secret_env_pair as _is_raw_secret_env_pair,
)
from research._mcp_hub_pkg.config_sync import (
    _is_raw_secret_header_pair as _is_raw_secret_header_pair,
)
from research._mcp_hub_pkg.config_sync import (
    _split_command_tokens as _split_command_tokens,
)
from research._mcp_hub_pkg.config_sync import (
    _strip_vault_placeholders as _strip_vault_placeholders,
)
from research._mcp_hub_pkg.config_sync import (
    detect_plaintext_secrets_in_mcp_config as detect_plaintext_secrets_in_mcp_config,
)
from research._mcp_hub_pkg.config_sync import (
    diff_mcp_server_configs as diff_mcp_server_configs,
)
from research._mcp_hub_pkg.config_sync import (
    mcp_json_to_servers_list as mcp_json_to_servers_list,
)
from research._mcp_hub_pkg.config_sync import (
    resolve_vault_placeholders_in_env as resolve_vault_placeholders_in_env,
)
from research._mcp_hub_pkg.config_sync import (
    resolve_vault_placeholders_in_headers as resolve_vault_placeholders_in_headers,
)
from research._mcp_hub_pkg.config_sync import (
    servers_list_to_mcp_json as servers_list_to_mcp_json,
)
from research._mcp_hub_pkg.manager import (
    MCPHubManager as MCPHubManager,
)
from research._mcp_hub_pkg.vault import (
    VAULT_PLACEHOLDER_RE as VAULT_PLACEHOLDER_RE,
)
from research._mcp_hub_pkg.vault import (
    VAULT_PLACEHOLDER_SEARCH_RE as VAULT_PLACEHOLDER_SEARCH_RE,
)
from research._mcp_hub_pkg.vault import (
    MCPVaultManager as MCPVaultManager,
)
from research._mcp_hub_pkg.vault import (
    _builtin_vault_scope_for_ref as _builtin_vault_scope_for_ref,
)
from research._mcp_hub_pkg.vault import (
    _clean_vault_ref_name as _clean_vault_ref_name,
)
from research._mcp_hub_pkg.vault import (
    _normalize_allowed_origins as _normalize_allowed_origins,
)
from research._mcp_hub_pkg.vault import (
    _normalize_allowed_servers as _normalize_allowed_servers,
)
from research._mcp_hub_pkg.vault import (
    extract_vault_refs_from_server_config as extract_vault_refs_from_server_config,
)
from research._mcp_hub_pkg.vault import (
    get_server_origin_from_config as get_server_origin_from_config,
)
from research._mcp_hub_pkg.vault import (
    normalize_mcp_origin as normalize_mcp_origin,
)
from research.capabilities import Risk as Risk
from research.capabilities import ToolRequest as ToolRequest

_enable_facade_sync(
    __name__,
    (_mh_catalog, _mh_vault, _mh_config_sync, _mh_manager),
)
