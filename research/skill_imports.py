"""Offline NVIDIA catalog import with reviewed digests and atomic activation."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from research import ingest
from research.atomic_io import atomic_write_json
from research.plugin_manager import PluginScanner, parse_skill_md_frontmatter
from research.plugin_paths import _workspace_lock as _workspace_lock
from research.plugin_paths import contained_path as contained_path
from research.plugin_paths import verify_installed_import as verify_installed_import
from research.subprocess_win32 import no_window_kwargs

MAX_FILES = 128
MAX_BYTES = 2 * 1024 * 1024


def _git(root: Path, *args: str) -> str:
    return _git_bytes(root, *args).decode("utf-8").strip()


def _git_bytes(root: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["git", "--no-lazy-fetch", "-C", str(root), *args],
        check=False,
        **no_window_kwargs({"capture_output": True, "timeout": 15}),
    )
    if result.returncode:
        raise ValueError("Catalog must be a readable Git checkout")
    return result.stdout


def preview_plugin(
    source: str,
    plugin_path: str,
    revision: str,
    *,
    verify_signature: bool = False,
    verifier_python: str | None = None,
) -> dict:
    """Inspect a plugin's skill surfaces and retain executable declarations as metadata."""
    root = Path(source).absolute()
    directory = contained_path(root, plugin_path)
    manifest_path = contained_path(directory, ".claude-plugin/plugin.json")
    if manifest_path.stat().st_size > MAX_BYTES:
        raise ValueError("Oversized plugin manifest")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("Plugin manifest must be an object")
    declarations = manifest.get("skills", ["./skills"])
    if isinstance(declarations, str):
        declarations = [declarations]
    if not isinstance(declarations, list) or len(declarations) > MAX_FILES:
        raise ValueError("Invalid plugin skills declaration")
    paths = set()
    for declaration in declarations:
        base = contained_path(directory, str(declaration).removeprefix("./"))
        if (base / "SKILL.md").is_file():
            paths.add(base.relative_to(root).as_posix())
        else:
            for child in base.iterdir():
                if (child / "SKILL.md").is_file():
                    paths.add(child.relative_to(root).as_posix())
                if len(paths) > MAX_FILES:
                    raise ValueError("Plugin has too many skills")
    if not paths:
        raise ValueError("Plugin has no importable skills")
    skills = [preview_import(source, path, revision) for path in sorted(paths)]
    signature_receipt: str | dict = "not_performed"
    if verify_signature:
        from research.nvidia_signatures import verify_nvidia_bundle

        signature_receipt = verify_nvidia_bundle(directory, "plugin", verifier_python)
    return {
        "plugin": manifest.get("name", directory.name),
        "skills": skills,
        "executable_declarations": sorted(
            set(manifest) & {"hooks", "mcpServers", "commands", "agents"}
        ),
        "activation": "Import selected skills by path and digest",
        "signature_verification": signature_receipt,
    }


def preview_import(
    source: str,
    skill_path: str,
    revision: str,
    *,
    verify_signature: bool = False,
    verifier_python: str | None = None,
) -> dict:
    """Inspect a selected skill in a pinned NVIDIA checkout without writing files."""
    root = Path(source).absolute()
    if ingest._is_symlink_or_reparse(str(root)) or not root.is_dir():
        raise ValueError("Invalid source checkout")
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("A full lowercase Git revision is required")
    if _git(root, "rev-parse", "HEAD") != revision:
        raise ValueError("Checkout revision differs from requested revision")
    origin = _git(root, "remote", "get-url", "origin").lower().removesuffix(".git")
    if origin not in (
        "https://github.com/nvidia/skills",
        "git@github.com:nvidia/skills",
    ):
        raise ValueError("Expected the NVIDIA/skills catalog origin")
    selected = contained_path(root, skill_path)
    if not selected.is_dir():
        raise ValueError("Select a directory containing SKILL.md")
    pending = [selected]
    directory_count = 1
    files: dict[str, str] = {}
    total = 0
    while pending:
        directory = pending.pop()
        for path in sorted(directory.iterdir()):
            safe = contained_path(root, path.relative_to(root).as_posix())
            if safe.is_dir():
                pending.append(safe)
                directory_count += 1
                if directory_count + len(files) > MAX_FILES:
                    raise ValueError("Skill exceeds the resource count limit")
                continue
            if not safe.is_file() or safe.stat().st_size > MAX_BYTES - total:
                raise ValueError("Unsupported or oversized skill resource")
            data = safe.read_bytes()
            total += len(data)
            if total > MAX_BYTES or len(files) >= MAX_FILES:
                raise ValueError("Skill exceeds the import budget")
            text = data.decode("utf-8")
            # Read committed blobs directly. Worktree status can invoke configured
            # Git filters or fsmonitor commands from the source checkout.
            object_name = f"{revision}:{safe.relative_to(root).as_posix()}"
            if int(_git(root, "cat-file", "-s", object_name)) > MAX_BYTES:
                raise ValueError("Committed resource exceeds the import budget")
            committed = _git_bytes(root, "cat-file", "blob", object_name)
            if data.replace(b"\r\n", b"\n") != committed.replace(b"\r\n", b"\n"):
                raise ValueError(
                    "Selected resource differs from its committed revision"
                )
            if ingest.scan_secret_content(text) is not None:
                raise ValueError("Secret material detected in catalog resources")
            relative = safe.relative_to(selected).as_posix()
            files[relative] = text
    if "SKILL.md" not in files:
        raise ValueError("Selected directory has no SKILL.md")
    frontmatter, _ = parse_skill_md_frontmatter(files["SKILL.md"])
    name = frontmatter.get("name", "")
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise ValueError("Skill requires a canonical name")
    license_files = sorted(root.glob("LICENSE*"))
    if not license_files:
        raise ValueError("Catalog license is missing")
    license_path = contained_path(root, license_files[0].name)
    if license_path.stat().st_size > MAX_BYTES:
        raise ValueError("Oversized license")
    license_text = license_path.read_text(encoding="utf-8")
    if ingest.scan_secret_content(license_text) is not None:
        raise ValueError("Secret material detected in catalog license")
    plugin = {
        "id": "proj_nvidia_" + name.replace("-", "_"),
        "slug": "nvidia-" + name,
        "name": name,
        "description": frontmatter.get("description", ""),
        "scope": "project",
        "enabled": True,
        "skill_prompt": files["SKILL.md"],
    }
    scan = PluginScanner.scan(plugin, skill_text=files["SKILL.md"])
    if scan.blocked:
        raise ValueError("Skill rejected by PluginScanner")
    provenance = {
        "repository": "https://github.com/NVIDIA/skills",
        "revision": revision,
        "path": skill_path,
        "license": frontmatter.get("license", "See catalog license"),
        "license_text": license_text,
        "files": {p: hashlib.sha256(t.encode()).hexdigest() for p, t in files.items()},
    }
    receipt: str | dict = "not_performed"
    if verify_signature:
        from research.nvidia_signatures import verify_nvidia_bundle

        receipt = verify_nvidia_bundle(selected, "skill", verifier_python)
        for relative, text in files.items():
            if contained_path(selected, relative).read_bytes() != text.encode():
                raise ValueError("Skill changed during signature verification")
        provenance["signature_verification"] = receipt
    digest = hashlib.sha256(json.dumps(provenance, sort_keys=True).encode()).hexdigest()
    return {
        "digest": digest,
        "plugin": plugin,
        "provenance": provenance,
        "resources": files,
        "signature_verification": receipt,
        "scan": scan.to_dict(),
    }


def activate_import(
    workspace: str,
    preview: dict,
    approved_digest: str,
    expected_digest: str = "",
    verifier_python: str | None = None,
) -> dict:
    """Atomically publish a previously reviewed candidate, checking the active version."""
    # Reconstruct instead of accepting caller-supplied executable manifest fields.
    provenance = preview["provenance"]
    digest = hashlib.sha256(json.dumps(provenance, sort_keys=True).encode()).hexdigest()
    if digest != approved_digest or digest != preview["digest"]:
        raise ValueError("Candidate differs from the approved digest")
    resources = preview["resources"]
    metadata, _ = parse_skill_md_frontmatter(resources["SKILL.md"])
    name = metadata.get("name", "")
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise ValueError("Invalid skill name")
    slug = "nvidia-" + name
    hashes = {p: hashlib.sha256(t.encode()).hexdigest() for p, t in resources.items()}
    if hashes != provenance["files"]:
        raise ValueError("Candidate resources changed after review")
    if ingest.scan_secret_content(json.dumps(preview)) is not None:
        raise ValueError("Candidate contains secret material")
    manifest = {
        "id": "proj_nvidia_" + name.replace("-", "_"),
        "slug": slug,
        "name": name,
        "description": metadata.get("description", ""),
        "scope": "project",
        "enabled": True,
        "import_digest": digest,
        "import_provenance": provenance,
        "import_revision_dir": "versions/" + digest,
    }
    if PluginScanner.scan(manifest, skill_text=resources["SKILL.md"]).blocked:
        raise ValueError("Candidate rejected by PluginScanner")
    if provenance.get("signature_verification"):
        from research.nvidia_signatures import verify_nvidia_bundle

        with tempfile.TemporaryDirectory(prefix="hugur-skill-signature-") as temporary:
            verification_root = Path(temporary)
            for relative, content in resources.items():
                output = contained_path(verification_root, relative)
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(content.encode())
            if (
                verify_nvidia_bundle(verification_root, "skill", verifier_python)
                != provenance["signature_verification"]
            ):
                raise ValueError("Skill signature differs from the reviewed receipt")
    with _workspace_lock(Path(workspace).absolute()) as skills:
        target = contained_path(skills, slug)
        target.mkdir(exist_ok=True)
        active = contained_path(target, "pai-plugin.json")
        if not active.exists() and any(p.name != "versions" for p in target.iterdir()):
            raise ValueError("Import would overwrite an unmanaged skill directory")
        old = json.loads(active.read_text(encoding="utf-8")) if active.exists() else {}
        if old.get("import_digest", "") != expected_digest:
            raise ValueError("Active skill changed. Preview again before updating")
        if old and not old.get("import_digest"):
            raise ValueError("Import would overwrite an unmanaged skill")
        versions = contained_path(target, "versions")
        versions.mkdir(exist_ok=True)
        version = contained_path(versions, digest)
        if not version.exists():
            stage = Path(tempfile.mkdtemp(prefix=".stage-", dir=versions))
            try:
                for relative, content in resources.items():
                    output = contained_path(stage, relative)
                    output.parent.mkdir(parents=True, exist_ok=True)
                    output.write_text(content, encoding="utf-8", newline="")
                atomic_write_json(stage / "import.json", manifest)
                os.replace(stage, version)
            finally:
                if stage.exists():
                    if not stage.resolve().is_relative_to(versions.resolve()):
                        raise ValueError(
                            "Temporary import directory escaped its version root"
                        )
                    shutil.rmtree(stage)
        verify_installed_import(target, manifest)
        manifest["previous_digest"] = old.get("import_digest", "")
        atomic_write_json(active, manifest, reject_symlinks=True)
        return manifest


def rollback_import(workspace: str, slug: str, expected_digest: str) -> dict:
    """Restore the preceding imported version with the same atomic publication."""
    if not re.fullmatch(r"nvidia-[a-z0-9]+(?:-[a-z0-9]+)*", slug):
        raise ValueError("Invalid imported skill slug")
    with _workspace_lock(Path(workspace).absolute()) as skills:
        target = contained_path(skills, slug)
        active = contained_path(target, "pai-plugin.json")
        old = json.loads(active.read_text(encoding="utf-8"))
        previous = old.get("previous_digest", "")
        if old.get("import_digest") != expected_digest or not re.fullmatch(
            r"[0-9a-f]{64}", previous
        ):
            raise ValueError("Active version differs or has no rollback version")
        saved = contained_path(target, f"versions/{previous}/import.json")
        manifest = json.loads(saved.read_text(encoding="utf-8"))
        verify_installed_import(target, manifest)
        manifest["previous_digest"] = expected_digest
        atomic_write_json(active, manifest, reject_symlinks=True)
        return manifest


def run_command(args) -> int:
    try:
        if args.skills_action in {
            "verify",
            "preview-registration",
            "register-plugin",
            "plugin-servers",
            "connect-plugin",
            "run-hook",
        }:
            from research import plugin_runtime
            from research.nvidia_signatures import verify_nvidia_bundle

            verifier = args.verifier_python
            if args.skills_action == "verify":
                result = verify_nvidia_bundle(Path(args.directory), args.kind, verifier)
            elif args.skills_action in {"preview-registration", "register-plugin"}:
                candidate = plugin_runtime.preview_registration(
                    args.directory, verifier
                )
                if args.skills_action == "register-plugin":
                    result = plugin_runtime.register_plugin(
                        args.workspace,
                        candidate,
                        args.approved_digest,
                        args.expected_digest,
                        verifier,
                    )
                else:
                    result = {k: v for k, v in candidate.items() if k != "resources"}
            elif args.skills_action == "plugin-servers":
                result = {
                    "servers": plugin_runtime.registered_mcp_servers(
                        args.workspace, args.plugin, verifier
                    )
                }
            elif args.skills_action == "run-hook":
                result = plugin_runtime.run_plugin_hooks(
                    args.workspace,
                    args.plugin,
                    args.event,
                    json.loads(args.payload),
                    approved_digest=args.approved_digest,
                    confirm_fn=(lambda _: args.allow_execution),
                    verifier_python=verifier,
                )
            else:
                from research.mcp_hub import MCPHubManager

                hub = MCPHubManager()
                try:
                    result = {
                        "servers": plugin_runtime.connect_plugin_mcp(
                            args.workspace,
                            args.plugin,
                            hub,
                            lambda _: args.allow_execution,
                            verifier,
                            approved_digest=args.approved_digest,
                        )
                    }
                finally:
                    for name in hub.get_live_clients():
                        hub.disconnect_server(name)
        elif args.skills_action == "rollback":
            result = rollback_import(args.workspace, args.slug, args.expected_digest)
        elif args.skills_action == "preview-plugin":
            result = preview_plugin(
                args.source,
                args.plugin_path,
                args.revision,
                verify_signature=args.verify_signature,
                verifier_python=args.verifier_python,
            )
        else:
            result = preview_import(
                args.source,
                args.skill_path,
                args.revision,
                verify_signature=args.verify_signature,
                verifier_python=args.verifier_python,
            )
            workspace = Path(args.workspace).absolute()
            active = contained_path(
                workspace, f".hugur/skills/{result['plugin']['slug']}/pai-plugin.json"
            )
            current = (
                json.loads(active.read_text(encoding="utf-8"))
                if active.exists()
                else {}
            )
            previous_files = current.get("import_provenance", {}).get("files", {})
            candidate_files = result["provenance"]["files"]
            result["changes"] = {
                "previous_digest": current.get("import_digest", ""),
                "added": sorted(set(candidate_files) - set(previous_files)),
                "removed": sorted(set(previous_files) - set(candidate_files)),
                "modified": sorted(
                    p
                    for p in set(previous_files) & set(candidate_files)
                    if previous_files[p] != candidate_files[p]
                ),
            }
            if args.skills_action in ("import", "update"):
                result = activate_import(
                    args.workspace,
                    result,
                    args.approved_digest,
                    args.expected_digest,
                    args.verifier_python,
                )
        print(json.dumps(result, ensure_ascii=True, indent=2))
        return 0
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(json.dumps({"success": False, "error": str(exc)}))
        return 1


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser(
        "skills", help="Preview, import, update or roll back NVIDIA skills"
    )
    actions = parser.add_subparsers(dest="skills_action", required=True)
    for action in (
        "verify",
        "preview-registration",
        "register-plugin",
        "plugin-servers",
        "connect-plugin",
        "run-hook",
    ):
        command = actions.add_parser(action)
        command.add_argument("--verifier-python", default=None)
        command.add_argument("--workspace", default=str(Path.cwd()))
        if action in {"verify", "preview-registration", "register-plugin"}:
            command.add_argument("--directory", required=True)
        else:
            command.add_argument("--plugin", required=True)
        if action == "verify":
            command.add_argument("--kind", choices=("skill", "plugin"), default="skill")
        if action == "register-plugin":
            command.add_argument("--approved-digest", required=True)
            command.add_argument("--expected-digest", default="")
        if action in {"run-hook", "connect-plugin"}:
            command.add_argument("--allow-execution", action="store_true")
            command.add_argument("--approved-digest", required=True)
        if action == "run-hook":
            command.add_argument(
                "--event",
                required=True,
                choices=(
                    "SessionStart",
                    "UserPromptSubmit",
                    "PreToolUse",
                    "PostToolUse",
                    "Stop",
                ),
            )
            command.add_argument("--payload", default="{}")
        command.set_defaults(skills_handler=run_command)
    for action in ("preview", "preview-plugin", "import", "update", "rollback"):
        command = actions.add_parser(action)
        command.add_argument("--workspace", default=str(Path.cwd()))
        command.add_argument("--expected-digest", default="")
        command.add_argument("--verifier-python", default=None)
        command.add_argument("--verify-signature", action="store_true")
        if action == "rollback":
            command.add_argument("--slug", required=True)
        else:
            command.add_argument("--source", required=True)
            if action == "preview-plugin":
                command.add_argument("--plugin-path", required=True)
            else:
                command.add_argument("--skill-path", required=True)
            command.add_argument("--revision", required=True)
        if action in ("import", "update"):
            command.add_argument("--approved-digest", required=True)
        command.set_defaults(skills_handler=run_command)
