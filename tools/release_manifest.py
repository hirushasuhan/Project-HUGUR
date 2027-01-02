#!/usr/bin/env python3
"""Shared release artifact manifest and checksum helpers for `tools/` scripts.

Provides a single Python 3.12+ standard-library-only implementation of:
  - Loading and validating `packaging/release_artifacts.json`.
  - Flattening `required_paths` (with optional `research/{fname}` expansion).
  - Listing categorized artifact paths for Desktop CI change detection.
  - Filtering safe relative `.json` research data filenames without traversal
    or drive prefixes.
  - Parsing `SHA256SUMS.txt` (64-character lowercase hex validation, leading
    `*` binary-marker stripping, and support for filenames containing spaces).
  - Computing lowercase SHA-256 file digests via `hashlib.file_digest`.
"""

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from types import MappingProxyType

try:
    from tools.hash_utils import sha256_file
except ModuleNotFoundError:
    from hash_utils import sha256_file  # type: ignore[no-redef]

ARTIFACT_MANIFEST_REL = Path("packaging") / "release_artifacts.json"
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclasses.dataclass(frozen=True)
class ReleaseArtifactManifest:
    """Validated, immutable representation of `packaging/release_artifacts.json`."""

    research_data_files: tuple[str, ...]
    required_paths: Mapping[str, tuple[str, ...]]
    forbidden_paths: tuple[str, ...]
    format_version: int | None = None

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-compatible dictionary copy for legacy callers."""
        result: dict[str, object] = {}
        if self.format_version is not None:
            result["format"] = self.format_version
        result["research_data_files"] = list(self.research_data_files)
        result["required_paths"] = {
            category: list(entries) for category, entries in self.required_paths.items()
        }
        result["forbidden_paths"] = list(self.forbidden_paths)
        return result


def normalize_manifest_path(path: str) -> str:
    """Normalize Windows/POSIX separators and strip leading './' prefixes."""
    norm = path.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def load_release_artifact_manifest(
    manifest_path: Path,
    *,
    require_research_data_files: bool = True,
    require_required_paths: bool = True,
    require_forbidden_paths: bool = False,
    strict_entries: bool = False,
) -> ReleaseArtifactManifest:
    """Load and validate `packaging/release_artifacts.json` into an immutable manifest.

    Raises:
        FileNotFoundError: If `manifest_path` does not exist.
        OSError: If `manifest_path` cannot be read.
        ValueError: If the file contains invalid JSON or violates schema constraints.
    """
    if not manifest_path.is_file():
        raise FileNotFoundError(
            f"Shared release artifact manifest not found: {manifest_path}"
        )

    raw_text = manifest_path.read_text(encoding="utf-8")
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {manifest_path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ValueError(
            f"Invalid artifact manifest format in {manifest_path}: expected JSON object"
        )

    raw_format = data.get("format")
    format_version = (
        raw_format
        if isinstance(raw_format, int) and not isinstance(raw_format, bool)
        else None
    )

    raw_research = data.get("research_data_files")
    research_files: list[str] = []
    if raw_research is None:
        if require_research_data_files:
            raise ValueError(
                f"Artifact manifest missing non-empty 'research_data_files': {manifest_path}"
            )
    elif not isinstance(raw_research, list):
        if require_research_data_files or strict_entries:
            raise ValueError(
                f"Artifact manifest missing non-empty 'research_data_files': {manifest_path}"
            )
    else:
        if require_research_data_files and not raw_research:
            raise ValueError(
                f"Artifact manifest missing non-empty 'research_data_files': {manifest_path}"
            )
        for item in raw_research:
            if isinstance(item, str) and item.strip():
                research_files.append(item)
            elif strict_entries:
                raise ValueError(
                    f"Invalid research_data_files entry {item!r} in {manifest_path}"
                )

    raw_required = data.get("required_paths")
    required_map: dict[str, tuple[str, ...]] = {}
    if raw_required is None:
        if require_required_paths:
            raise ValueError(
                f"Artifact manifest missing non-empty 'required_paths': {manifest_path}"
            )
    elif not isinstance(raw_required, dict):
        if require_required_paths or strict_entries:
            raise ValueError(
                f"Artifact manifest missing non-empty 'required_paths': {manifest_path}"
            )
    else:
        if require_required_paths and not raw_required:
            raise ValueError(
                f"Artifact manifest missing non-empty 'required_paths': {manifest_path}"
            )
        for category, entries in raw_required.items():
            if not isinstance(category, str) or not isinstance(entries, list):
                if strict_entries:
                    raise ValueError(
                        f"Invalid required_paths category {category!r} in {manifest_path}"
                    )
                continue
            cleaned_entries: list[str] = []
            for item in entries:
                if isinstance(item, str) and item.strip():
                    cleaned_entries.append(item)
                elif strict_entries:
                    raise ValueError(
                        f"Invalid required_paths entry {item!r} under {category!r} in {manifest_path}"
                    )
            required_map[category] = tuple(cleaned_entries)

    raw_forbidden = data.get("forbidden_paths")
    forbidden_files: list[str] = []
    if raw_forbidden is None:
        if require_forbidden_paths:
            raise ValueError(
                f"Artifact manifest missing 'forbidden_paths' list: {manifest_path}"
            )
    elif not isinstance(raw_forbidden, list):
        raise ValueError(
            f"Artifact manifest 'forbidden_paths' must be a list: {manifest_path}"
        )
    else:
        for item in raw_forbidden:
            if isinstance(item, str) and item.strip():
                forbidden_files.append(item)
            elif strict_entries:
                raise ValueError(
                    f"Invalid forbidden_paths entry {item!r} in {manifest_path}"
                )

    return ReleaseArtifactManifest(
        research_data_files=tuple(research_files),
        required_paths=MappingProxyType(required_map),
        forbidden_paths=tuple(forbidden_files),
        format_version=format_version,
    )


def flatten_required_paths(
    artifact_manifest: ReleaseArtifactManifest | Mapping[str, object],
    *,
    include_research_data: bool = False,
) -> list[str]:
    """Flatten `required_paths` in insertion order, optionally expanding `research_data_files`."""
    if isinstance(artifact_manifest, ReleaseArtifactManifest):
        required_groups: object = artifact_manifest.required_paths
        research_files: object = artifact_manifest.research_data_files
    else:
        required_groups = artifact_manifest.get("required_paths", {})
        research_files = artifact_manifest.get("research_data_files", ())

    if not isinstance(required_groups, Mapping):
        return []

    paths: list[str] = []
    seen: set[str] = set()
    for group_paths in required_groups.values():
        if not isinstance(group_paths, (list, tuple)):
            continue
        for entry in group_paths:
            if isinstance(entry, str) and entry and entry not in seen:
                seen.add(entry)
                paths.append(entry)

    if include_research_data and isinstance(research_files, (list, tuple)):
        for fname in research_files:
            if isinstance(fname, str) and fname:
                rel = fname if fname.startswith("research/") else f"research/{fname}"
                if rel not in seen:
                    seen.add(rel)
                    paths.append(rel)

    return paths


def list_categorized_artifact_paths(
    manifest: ReleaseArtifactManifest,
) -> list[tuple[str, str]]:
    """Return normalized `(path, reason)` tuples for Desktop CI change detection."""
    results: list[tuple[str, str]] = []
    for item in manifest.research_data_files:
        norm = normalize_manifest_path(item)
        if not norm.startswith("research/"):
            norm = f"research/{norm}"
        results.append((norm, "release_artifacts:research_data_files"))

    for category, entries in manifest.required_paths.items():
        for item in entries:
            norm = normalize_manifest_path(item)
            results.append((norm, f"release_artifacts:required_paths:{category}"))

    return results


def is_safe_research_json_filename(name: object) -> bool:
    """Return True if `name` is a safe relative `.json` path without traversal or drive prefixes."""
    if not isinstance(name, str) or not name.endswith(".json"):
        return False
    if "\\" in name or ":" in name:
        return False
    return all(part not in ("", ".", "..") for part in name.split("/"))


def filter_safe_research_json_files(entries: Iterable[object]) -> tuple[str, ...]:
    """Filter and deduplicate safe relative `.json` research filenames preserving order."""
    validated: list[str] = []
    seen: set[str] = set()
    for item in entries:
        if is_safe_research_json_filename(item):
            assert isinstance(item, str)
            if item not in seen:
                seen.add(item)
                validated.append(item)
    return tuple(validated)


def load_safe_research_data_files(manifest_path: Path) -> tuple[str, ...]:
    """Load safe `.json` research filenames from `manifest_path`, falling back to `required_paths.research_data`."""
    manifest = load_release_artifact_manifest(
        manifest_path,
        require_research_data_files=False,
        require_required_paths=False,
        require_forbidden_paths=False,
        strict_entries=False,
    )
    raw_entries: tuple[str, ...] = manifest.research_data_files
    if not raw_entries:
        req_research = manifest.required_paths.get("research_data", ())
        raw_entries = tuple(
            p.split("/", 1)[1]
            for p in req_research
            if isinstance(p, str) and p.startswith("research/")
        )
    return filter_safe_research_json_files(raw_entries)


def parse_sha256sums(sums_path: Path) -> dict[str, str]:
    """Parse a `SHA256SUMS.txt` file into `{filename: lowercase_hex_digest}`.

    Supports GNU `sha256sum` leading `*` binary markers and filenames containing
    spaces, while enforcing 64-character lowercase hex digest validation.
    """
    entries: dict[str, str] = {}
    for line_no, raw_line in enumerate(
        sums_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            raise ValueError(f"Malformed SHA256SUMS.txt line {line_no}: {raw_line!r}")
        digest = parts[0].lower()
        fname = parts[1].lstrip("*").strip()
        if not fname:
            raise ValueError(
                f"Malformed SHA256SUMS.txt line {line_no}: missing filename in {raw_line!r}"
            )
        if not HEX64_RE.match(digest):
            raise ValueError(
                f"Invalid SHA-256 hex on SHA256SUMS.txt line {line_no}: {digest!r}"
            )
        entries[fname] = digest
    return entries


__all__ = [
    "ARTIFACT_MANIFEST_REL",
    "HEX64_RE",
    "ReleaseArtifactManifest",
    "sha256_file",
]
