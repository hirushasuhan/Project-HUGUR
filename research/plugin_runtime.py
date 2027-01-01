"""Project plugin registration and explicitly granted hook/MCP execution."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from research import ephemeral_policy, ingest, mcp_client
from research.atomic_io import atomic_write_json
from research.capabilities import Grant, Risk, Tool, ToolBroker
from research.nvidia_signatures import verify_nvidia_bundle
from research.plugin_paths import _workspace_lock, contained_path
from research.subprocess_win32 import no_window_kwargs

MAX_PLUGIN_BYTES = 32 * 1024 * 1024
MAX_PLUGIN_ENTRIES = 1024


def _capture(root: Path) -> dict[str, str]:
    if not root.is_dir() or ingest._is_symlink_or_reparse(str(root)):
        raise ValueError("Invalid plugin directory")
    pending = [root]
    files = {}
    size = 0
    visited = 0
    while pending:
        for entry in pending.pop().iterdir():
            visited += 1
            if visited > MAX_PLUGIN_ENTRIES:
                raise ValueError("Plugin exceeds entry limit")
            relative = entry.relative_to(root).as_posix()
            path = contained_path(root, relative)
            if path.is_dir():
                pending.append(path)
                continue
            if not path.is_file() or path.stat().st_size > MAX_PLUGIN_BYTES - size:
                raise ValueError("Plugin contains oversized or unsupported files")
            data = path.read_bytes()
            size += len(data)
            if size > MAX_PLUGIN_BYTES:
                raise ValueError("Plugin exceeds byte limit")
            if ingest.scan_secret_content(data.decode("utf-8", errors="replace")):
                raise ValueError("Plugin contains credential material")
            files[relative] = base64.b64encode(data).decode("ascii")
    return files


def _hashes(files: dict[str, str]) -> dict[str, str]:
    return {
        name: hashlib.sha256(base64.b64decode(data, validate=True)).hexdigest()
        for name, data in files.items()
    }


def _manifest(root: Path) -> dict:
    for relative in (
        ".codex-plugin/plugin.json",
        ".claude-plugin/plugin.json",
        "plugin.json",
    ):
        path = contained_path(root, relative)
        if path.is_file():
            if path.stat().st_size > 1024 * 1024:
                raise ValueError("Oversized plugin manifest")
            value = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                raise ValueError("Plugin manifest must be an object")
            return value
    raise ValueError("Plugin manifest is missing")


def _read_declaration(root: Path, declaration):
    if isinstance(declaration, str):
        path = contained_path(root, declaration.removeprefix("./"))
        if path.stat().st_size > 1024 * 1024:
            raise ValueError("Oversized plugin declaration")
        return json.loads(path.read_text(encoding="utf-8"))
    if declaration is None:
        return {}
    if not isinstance(declaration, dict):
        raise ValueError("Plugin declaration must be a path or object")
    return declaration


def _expand(value, root: Path):
    if isinstance(value, dict):
        return {k: _expand(v, root) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v, root) for v in value]
    if isinstance(value, str):
        for marker in (
            "${CLAUDE_PLUGIN_ROOT}",
            "${CODEX_PLUGIN_ROOT}",
            "${PLUGIN_ROOT}",
        ):
            value = value.replace(marker, str(root))
    return value


def _declarations(root: Path) -> dict:
    manifest = _manifest(root)
    hooks_value = manifest.get("hooks")
    if hooks_value is None and (root / "hooks/hooks.json").is_file():
        hooks_value = "hooks/hooks.json"
    hooks_doc = _read_declaration(root, hooks_value)
    hooks = hooks_doc.get("hooks", hooks_doc)
    if not isinstance(hooks, dict):
        raise ValueError("Plugin hooks must be an event map")
    for event, groups in hooks.items():
        if event not in {
            "SessionStart",
            "UserPromptSubmit",
            "PreToolUse",
            "PostToolUse",
            "Stop",
        }:
            raise ValueError("Unsupported plugin hook event")
        if not isinstance(groups, list) or len(groups) > 16:
            raise ValueError("Invalid hook groups")
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                raise ValueError("Invalid hook declaration")
            if (
                not isinstance(group.get("matcher", ""), str)
                or len(group.get("matcher", "")) > 256
            ):
                raise ValueError("Invalid hook matcher")
            if len(group["hooks"]) > 16:
                raise ValueError("Too many hooks")
            for hook in group["hooks"]:
                if (
                    not isinstance(hook, dict)
                    or hook.get("type") != "command"
                    or not isinstance(hook.get("command"), str)
                ):
                    raise ValueError("Only command hooks are supported")
                timeout = hook.get("timeout", 10)
                if (
                    isinstance(timeout, bool)
                    or not isinstance(timeout, (int, float))
                    or not 0 < timeout <= 60
                ):
                    raise ValueError("Hook timeout must be within 60 seconds")
    servers_value = manifest.get("mcpServers")
    if servers_value is None and (root / ".mcp.json").is_file():
        servers_value = ".mcp.json"
    servers_doc = _read_declaration(root, servers_value)
    servers = servers_doc.get("mcpServers", servers_doc)
    if not isinstance(servers, dict) or len(servers) > 25:
        raise ValueError("Invalid plugin MCP servers")
    for name, cfg in servers.items():
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name) or not isinstance(cfg, dict):
            raise ValueError("Invalid plugin MCP identity")
        if cfg.get("url") or cfg.get("type", "stdio") != "stdio":
            raise ValueError("NVIDIA plugin MCP servers must use local stdio")
        command = cfg.get("command")
        args = cfg.get("args", [])
        if not isinstance(command, str) or not isinstance(args, list):
            raise ValueError("Invalid plugin MCP command")
        mcp_client.validate_mcp_command([command, *args], allow_unpinned=False)
        from research.mcp_hub import VAULT_PLACEHOLDER_RE, is_secret_env_pair

        environment = cfg.get("env", {})
        if not isinstance(environment, dict):
            raise ValueError("Plugin MCP environment must be an object")
        public_environment = {}
        for key, value in environment.items():
            if (
                not isinstance(key, str)
                or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", key)
                or not isinstance(value, str)
            ):
                raise ValueError("Invalid plugin MCP environment entry")
            if VAULT_PLACEHOLDER_RE.fullmatch(value):
                continue
            if is_secret_env_pair(key, value):
                raise ValueError(
                    "Plugin MCP credentials must use scoped vault references"
                )
            public_environment[key] = value
        mcp_client.build_safe_mcp_env(public_environment)
    return {"hooks": hooks, "mcpServers": servers}


def preview_registration(directory: str, verifier_python: str | None = None) -> dict:
    """Capture and verify a complete plugin without publishing or running it."""
    source = Path(directory).absolute()
    resources = _capture(source)
    signature = verify_nvidia_bundle(source, "plugin", verifier_python)
    if _capture(source) != resources:
        raise ValueError("Plugin changed during signature verification")
    manifest = _manifest(source)
    name = manifest.get("name", "")
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise ValueError("Invalid plugin name")
    declarations = _declarations(source)
    identity = {"name": name, "files": _hashes(resources), "signature": signature}
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return {
        "digest": digest,
        "identity": identity,
        "resources": resources,
        "declarations": declarations,
    }


def register_plugin(
    workspace: str,
    preview: dict,
    approved_digest: str,
    expected_digest: str = "",
    verifier_python: str | None = None,
) -> dict:
    """Publish one verified plugin version. Registration grants no execution rights."""
    if ephemeral_policy.is_ephemeral_active():
        raise ValueError("Ephemeral sessions cannot register persistent plugins")
    identity = preview["identity"]
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    if (
        digest != approved_digest
        or preview["digest"] != digest
        or _hashes(preview["resources"]) != identity["files"]
    ):
        raise ValueError("Plugin differs from the approved preview")
    name = identity["name"]
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise ValueError("Invalid plugin name")
    project = Path(workspace).absolute()
    with _workspace_lock(project):
        target = contained_path(project, f".hugur/plugins/{name}")
        target.mkdir(parents=True, exist_ok=True)
        active = contained_path(target, "active.json")
        old = json.loads(active.read_text(encoding="utf-8")) if active.exists() else {}
        if old.get("digest", "") != expected_digest:
            raise ValueError(
                "Plugin registration changed. Preview the active version again"
            )
        versions = contained_path(target, "versions")
        versions.mkdir(exist_ok=True)
        version = contained_path(versions, digest)
        if not version.exists():
            stage = Path(tempfile.mkdtemp(prefix=".stage-", dir=versions))
            try:
                bundle = stage / "bundle"
                bundle.mkdir()
                for relative, encoded in preview["resources"].items():
                    path = contained_path(bundle, relative)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(base64.b64decode(encoded, validate=True))
                if _hashes(_capture(bundle)) != identity["files"]:
                    raise ValueError("Plugin snapshot differs from preview")
                verified = verify_nvidia_bundle(bundle, "plugin", verifier_python)
                if verified != identity["signature"]:
                    raise ValueError("Plugin signature receipt differs from preview")
                _declarations(bundle)
                atomic_write_json(stage / "registration.json", identity)
                os.replace(stage, version)
            finally:
                if stage.exists():
                    if not stage.resolve().is_relative_to(versions.resolve()):
                        raise ValueError("Invalid plugin staging path")
                    shutil.rmtree(stage)
        registration = {
            "name": name,
            "digest": digest,
            "previous_digest": old.get("digest", ""),
        }
        load_registered_plugin(project, name, digest, verifier_python=verifier_python)
        atomic_write_json(active, registration, reject_symlinks=True)
        return registration


def load_registered_plugin(
    workspace: Path, name: str, digest: str = "", verifier_python: str | None = None
) -> tuple[Path, dict]:
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise ValueError("Invalid plugin name")
    target = contained_path(workspace, f".hugur/plugins/{name}")
    if not digest:
        digest = json.loads(
            contained_path(target, "active.json").read_text(encoding="utf-8")
        )["digest"]
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid plugin version")
    version = contained_path(target, "versions/" + digest)
    identity = json.loads(
        contained_path(version, "registration.json").read_text(encoding="utf-8")
    )
    if (
        hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        != digest
    ):
        raise ValueError("Plugin registration integrity check failed")
    bundle = contained_path(version, "bundle")
    if _hashes(_capture(bundle)) != identity["files"]:
        raise ValueError("Registered plugin files changed")
    if verify_nvidia_bundle(bundle, "plugin", verifier_python) != identity["signature"]:
        raise ValueError("Registered plugin signature no longer verifies")
    return bundle, identity


def registered_mcp_servers(
    workspace: str, name: str, verifier_python: str | None = None
) -> list[dict]:
    root, identity = load_registered_plugin(
        Path(workspace).absolute(), name, verifier_python=verifier_python
    )
    servers = _expand(_declarations(root)["mcpServers"], root)
    result = []
    for server, cfg in servers.items():
        tokens = mcp_client.validate_mcp_command(
            [cfg["command"], *cfg.get("args", [])], allow_unpinned=False
        )
        result.append(
            {
                **{
                    key: cfg[key]
                    for key in ("credential_ref", "secret_env_var", "secret_env_refs")
                    if key in cfg
                },
                "name": f"{name}__{server}",
                "transport": "stdio",
                "command": subprocess.list2cmdline(tokens)
                if os.name == "nt"
                else shlex.join(tokens),
                "env": cfg.get("env", {}),
                "read_only": True,
                "lockdown_mode": True,
                "plugin_digest": hashlib.sha256(
                    json.dumps(identity, sort_keys=True).encode()
                ).hexdigest(),
            }
        )
    return result


def registered_skills(workspace: Path, manager) -> list[dict]:
    """Expose signed registered plugin skills through ordinary project skill selection."""
    directory = contained_path(workspace, ".hugur/plugins")
    if not directory.is_dir():
        return []
    results: list[dict] = []
    for target in sorted(directory.iterdir()):
        if len(results) >= 128:
            break
        try:
            root, identity = load_registered_plugin(workspace, target.name)
            declarations = _manifest(root).get("skills", ["./skills"])
            if isinstance(declarations, str):
                declarations = [declarations]
            if not isinstance(declarations, list) or len(declarations) > 128:
                raise ValueError("Invalid plugin skill paths")
            for declaration in declarations:
                base = contained_path(root, declaration.removeprefix("./"))
                candidates = (
                    [base] if (base / "SKILL.md").is_file() else list(base.iterdir())
                )
                for skill in candidates[:128]:
                    item = manager._hydrate_bundle_from_dir(
                        skill, workspace, "project", ".hugur/plugins"
                    )
                    if item is not None:
                        slug = f"{identity['name']}-{item['slug']}"
                        item.update(
                            {
                                "id": "proj_"
                                + hashlib.sha256(slug.encode()).hexdigest()[:24],
                                "slug": slug,
                                "slash_command": "/" + slug,
                                "plugin_registration": target.name,
                                "scope": "project",
                            }
                        )
                        results.append(item)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return results


def connect_plugin_mcp(
    workspace: str,
    name: str,
    hub,
    confirm_fn,
    verifier_python: str | None = None,
    *,
    approved_digest: str,
) -> list[dict]:
    """Connect project-registered servers through the existing MCP transport policy."""
    if confirm_fn is None:
        raise ValueError("Plugin MCP execution requires an explicit approval channel")
    if ephemeral_policy.is_ephemeral_active():
        raise ValueError("Plugin execution is unavailable in ephemeral sessions")
    configs = registered_mcp_servers(workspace, name, verifier_python)
    if any(config["plugin_digest"] != approved_digest for config in configs):
        raise ValueError("MCP approval is for a different plugin version")
    existing = hub.get_live_clients()
    if any(config["name"] in existing for config in configs):
        raise ValueError(
            "A plugin server is already connected. Disconnect it before reconnecting"
        )
    connected = []
    try:
        for config in configs:
            connected.append(
                hub.connect_server_config(
                    config, confirm_fn=confirm_fn, allow_unpinned=False
                )
            )
    except Exception:
        for item in connected:
            hub.disconnect_server(item["name"])
        raise
    return connected


def run_plugin_hooks(
    workspace: str,
    name: str,
    event: str,
    payload: dict,
    *,
    approved_digest: str,
    confirm_fn=None,
    verifier_python: str | None = None,
) -> dict:
    """Run an explicitly approved event through ToolBroker with a one-call grant per hook."""
    if ephemeral_policy.is_ephemeral_active():
        raise ValueError("Plugin execution is unavailable in ephemeral sessions")
    root, identity = load_registered_plugin(
        Path(workspace).absolute(), name, verifier_python=verifier_python
    )
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    if digest != approved_digest:
        raise ValueError("Hook approval is for a different plugin version")
    raw_input = json.dumps(payload, ensure_ascii=True)
    if not isinstance(payload, dict) or event not in {
        "SessionStart",
        "UserPromptSubmit",
        "PreToolUse",
        "PostToolUse",
        "Stop",
    }:
        raise ValueError("Invalid hook event or payload")
    if len(raw_input.encode()) > 65536:
        raise ValueError("Hook input exceeds 64 KiB")
    groups = _declarations(root)["hooks"].get(event, [])
    results = []
    for group_index, group in enumerate(groups):
        matcher = group.get("matcher", "")
        if (
            matcher
            and matcher != "*"
            and str(payload.get("matcher", payload.get("tool_name", "")))
            not in matcher.split("|")
        ):
            continue
        for hook_index, hook in enumerate(group["hooks"]):
            tokens = shlex.split(hook["command"])
            tokens = _expand(tokens, root)
            if not tokens or any(
                t in {"-c", "/c", "-Command"}
                or any(c in t for c in ["\x00", "\n", "\r", ";", "|", "&", ">", "<"])
                for t in tokens
            ):
                raise ValueError("Hook command must directly launch a bundled script")
            interpreter = tokens[0]
            if interpreter in {
                "python",
                "python3",
                "python.exe",
                "python3.exe",
                "node",
                "node.exe",
                "/bin/sh",
                "bash",
                "sh",
            }:
                if len(tokens) < 2:
                    raise ValueError("Hook script is missing")
                script = Path(tokens[1])
                if not script.is_absolute():
                    script = root / script
                contained_path(root, script.relative_to(root).as_posix())
                tokens[0] = (
                    sys.executable
                    if interpreter in {"python", "python3", "python.exe", "python3.exe"}
                    else (shutil.which(interpreter) or interpreter)
                )
                if os.name == "nt" and script.suffix.lower() == ".cmd":
                    if any(
                        any(char in token for char in "%!^")
                        for token in [str(script), *tokens[2:]]
                    ):
                        raise ValueError(
                            "Windows hook arguments contain expansion characters"
                        )
                    shell = (
                        Path(os.environ.get("SystemRoot", r"C:\Windows"))
                        / "System32/cmd.exe"
                    )
                    tokens = [
                        str(shell),
                        "/d",
                        "/v:off",
                        "/c",
                        subprocess.list2cmdline([str(script), *tokens[2:]]),
                    ]
                else:
                    tokens[1] = str(script)
            else:
                executable = Path(tokens[0])
                if not executable.is_absolute():
                    executable = root / executable
                contained_path(root, executable.relative_to(root).as_posix())
                tokens[0] = str(executable)
            tool_name = f"{name}:{event}:{group_index}:{hook_index}:{digest[:12]}"
            hook_timeout = hook.get("timeout", 10)

            def execute(command=tokens, timeout=hook_timeout):
                environment = mcp_client.build_safe_mcp_env({})
                environment.update(
                    {
                        "PLUGIN_ROOT": str(root),
                        "CLAUDE_PLUGIN_ROOT": str(root),
                        "CODEX_PLUGIN_ROOT": str(root),
                    }
                )
                try:
                    completed = subprocess.run(
                        command,
                        check=False,
                        **no_window_kwargs(
                            {
                                "input": raw_input.encode(),
                                "capture_output": True,
                                "cwd": str(root),
                                "env": environment,
                                "timeout": timeout,
                            }
                        ),
                    )
                except subprocess.TimeoutExpired as exc:
                    raise ValueError("Plugin hook timed out") from exc
                if len(completed.stdout) + len(completed.stderr) > 1024 * 1024:
                    raise ValueError("Hook output exceeds 1 MiB")
                if completed.returncode:
                    raise ValueError("Plugin hook failed")
                output = completed.stdout.decode("utf-8").strip()
                return json.loads(output) if output else {}

            broker = ToolBroker(
                [Tool(tool_name, Risk.DESTRUCTIVE, execute)],
                [Grant(tool_name, max_calls=1)],
                confirm=confirm_fn,
            )
            results.append(broker.invoke(tool_name, {}, tainted=True))
    return {"plugin": name, "digest": digest, "event": event, "results": results}
