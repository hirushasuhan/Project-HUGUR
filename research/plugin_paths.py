"""Bounded plugin paths, snapshot integrity and publication locking."""

from __future__ import annotations

import hashlib
import json
import os
import re
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from research import ingest

MAX_FILES = 128
MAX_BYTES = 2 * 1024 * 1024


def contained_path(root: Path, relative: str) -> Path:
    """Reject traversal and links in every existing component."""
    parts = PurePosixPath(relative).parts
    if not parts or any(p in ("..", ".") or ":" in p or "\\" in p for p in parts):
        raise ValueError("Invalid catalog path")
    if PurePosixPath(relative).is_absolute():
        raise ValueError("Absolute catalog paths are rejected")
    candidate = root
    for part in parts:
        candidate = candidate / part
        if ingest._is_symlink_or_reparse(str(candidate)):
            raise ValueError("Linked catalog paths are rejected")
    if not candidate.resolve().is_relative_to(root.resolve()):
        raise ValueError("Path escaped its catalog root")
    return candidate


@contextmanager
def _workspace_lock(workspace: Path):
    # O_EXCL serializes cooperating processes. A crash leaves a visible lock.
    if not workspace.is_dir() or ingest._is_symlink_or_reparse(str(workspace)):
        raise ValueError("Invalid workspace")
    directory = contained_path(workspace, ".hugur/skills")
    directory.mkdir(parents=True, exist_ok=True)
    lock = directory / ".catalog-import.lock"
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        yield directory
    finally:
        os.close(fd)
        lock.unlink()


def verify_installed_import(target: Path, manifest: dict) -> Path:
    """Recheck the published resource snapshot before providing model context."""
    digest = manifest["import_digest"]
    provenance = manifest["import_provenance"]
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid import version")
    expected = hashlib.sha256(
        json.dumps(provenance, sort_keys=True).encode()
    ).hexdigest()
    if expected != digest or manifest["import_revision_dir"] != "versions/" + digest:
        raise ValueError("Import provenance was modified")
    root = contained_path(target, manifest["import_revision_dir"])
    hashes = provenance["files"]
    if not isinstance(hashes, dict) or not 1 <= len(hashes) <= MAX_FILES:
        raise ValueError("Invalid resource inventory")
    total = 0
    pending = [root]
    observed = set()
    visited = 0
    while pending:
        directory = pending.pop()
        for entry in directory.iterdir():
            visited += 1
            if visited > MAX_FILES * 2:
                raise ValueError("Installed bundle exceeds resource limit")
            relative = entry.relative_to(root).as_posix()
            path = contained_path(root, relative)
            if path.is_dir():
                pending.append(path)
            elif relative != "import.json":
                observed.add(relative)
    if observed != set(hashes):
        raise ValueError("Installed resource inventory changed")
    for relative, expected_hash in hashes.items():
        path = contained_path(root, relative)
        if path.stat().st_size > MAX_BYTES - total:
            raise ValueError("Installed resource exceeds budget")
        data = path.read_bytes()
        total += len(data)
        if total > MAX_BYTES or hashlib.sha256(data).hexdigest() != expected_hash:
            raise ValueError("Installed resource was modified")
    if "SKILL.md" not in hashes:
        raise ValueError("Missing skill resource")
    return root
