#!/usr/bin/env python3
"""Verify that all four HUGUR release version metadata files match an expected version.

Checked files:
  - VERSION
  - desktop/ui/VERSION
  - desktop/src-tauri/Cargo.toml ([package].version)
  - desktop/src-tauri/tauri.conf.json ("version")
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11 fallback
    tomllib = None  # type: ignore[assignment]

REPO_ROOT = Path(__file__).resolve().parent.parent

VERSION_FILES: tuple[str, ...] = (
    "VERSION",
    "desktop/ui/VERSION",
    "desktop/src-tauri/Cargo.toml",
    "desktop/src-tauri/tauri.conf.json",
)


def normalize_version(version: str) -> str:
    """Normalize a release version string by stripping whitespace and a leading 'v'/'V'."""
    return version.strip().lstrip("vV")


def _read_plain_version(path: Path) -> str:
    content = path.read_text(encoding="utf-8").strip()
    if not content:
        raise ValueError("file is empty")
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    if len(lines) != 1:
        raise ValueError(f"expected a single version line, found {len(lines)} lines")
    return lines[0]


def _read_cargo_toml_version(path: Path) -> str:
    raw = path.read_text(encoding="utf-8")
    if tomllib is not None:
        data = tomllib.loads(raw)
        package = data.get("package")
        if not isinstance(package, dict) or not isinstance(package.get("version"), str):
            raise ValueError("missing [package].version string")
        return package["version"].strip()

    in_package = False
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            in_package = stripped == "[package]"
            continue
        if in_package:
            match = re.match(r'^version\s*=\s*"([^"]+)"', stripped)
            if match:
                return match.group(1).strip()
    raise ValueError("missing [package].version string")


def _read_tauri_conf_version(path: Path) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    version = data.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError('missing top-level "version" string')
    return version.strip()


def read_release_versions(repo_root: Path = REPO_ROOT) -> tuple[dict[str, str], list[str]]:
    """Read versions from all four release metadata files.

    Returns (versions_by_relpath, errors).
    """
    readers = {
        "VERSION": _read_plain_version,
        "desktop/ui/VERSION": _read_plain_version,
        "desktop/src-tauri/Cargo.toml": _read_cargo_toml_version,
        "desktop/src-tauri/tauri.conf.json": _read_tauri_conf_version,
    }
    versions: dict[str, str] = {}
    errors: list[str] = []

    for rel_path in VERSION_FILES:
        abs_path = repo_root / rel_path
        if not abs_path.is_file():
            errors.append(f"{rel_path}: file not found")
            continue
        try:
            versions[rel_path] = readers[rel_path](abs_path)
        except Exception as exc:
            errors.append(f"{rel_path}: failed to read version ({exc})")

    return versions, errors


def verify_release_versions(expected_version: str, repo_root: Path = REPO_ROOT) -> list[str]:
    """Compare all four release metadata files against expected_version.

    Returns a list of human-readable mismatch/error strings (empty means aligned).
    """
    expected = normalize_version(expected_version)
    if not expected:
        return ["Expected release version is empty."]

    versions, errors = read_release_versions(repo_root=repo_root)
    mismatches = list(errors)
    for rel_path in VERSION_FILES:
        if rel_path not in versions:
            continue
        actual = versions[rel_path]
        if actual != expected:
            mismatches.append(
                f"{rel_path}: expected '{expected}', found '{actual}'"
            )
    return mismatches


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify release version alignment across VERSION, desktop/ui/VERSION, Cargo.toml, and tauri.conf.json."
    )
    parser.add_argument(
        "--version",
        "-v",
        required=True,
        help="Expected release version (e.g. 1.5.4-beta.1 or v1.5.4-beta.1)",
    )
    parser.add_argument(
        "--repo-root",
        default=str(REPO_ROOT),
        help="Repository root directory (defaults to parent of tools/)",
    )
    args = parser.parse_args(argv)

    expected = normalize_version(args.version)
    repo_root = Path(args.repo_root).resolve()
    mismatches = verify_release_versions(expected, repo_root=repo_root)

    if mismatches:
        print(f"ERROR: Release version alignment check failed for version '{expected}':", file=sys.stderr)
        for item in mismatches:
            print(f"  - {item}", file=sys.stderr)
        return 1

    print(f"OK: All {len(VERSION_FILES)} release version files match '{expected}'.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
