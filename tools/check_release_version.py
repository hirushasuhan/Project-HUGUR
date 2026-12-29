#!/usr/bin/env python3
"""
Release Version Alignment Checker for HUGUR AI.

Validates that the release version matches the five canonical release metadata files:
  1. VERSION (line 1)
  2. desktop/ui/VERSION (line 1)
  3. desktop/ui/index.html (#update-status-title)
  4. desktop/src-tauri/Cargo.toml ([package].version)
  5. desktop/src-tauri/tauri.conf.json (version)

Treats core/Cargo.toml as an independent crate version unless --include-core-crate
is explicitly enabled. Fails closed (exit code 1) on any mismatch or missing file.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from html.parser import HTMLParser
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parent.parent

SEMVER_REGEX = re.compile(
    r"^v?(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)(?:-(?P<prerelease>[0-9A-Za-z.-]+))?$"
)
UI_HTML_VERSION_REGEX = re.compile(
    r"(?<![0-9A-Za-z._-])([vV]?\d+\.\d+\.\d+(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?)(?![0-9A-Za-z_-])"
)
UI_HTML_NEUTRAL_PLACEHOLDERS: frozenset[str] = frozenset(
    {
        "Checking update status...",
    }
)


def normalize_version(raw: str) -> str:
    """Strip whitespace and leading v/V, and validate semantic version format."""
    cleaned = raw.strip().lstrip("vV")
    if not SEMVER_REGEX.match(cleaned):
        raise ValueError(
            f"Invalid semantic version '{raw}'. Expected format: X.Y.Z or X.Y.Z-prerelease"
        )
    return cleaned


def _read_plain_version_file(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"Missing version file: {path}")
    first_line = path.read_text(encoding="utf-8").splitlines()
    if not first_line or not first_line[0].strip():
        raise ValueError(f"Empty version file: {path}")
    return first_line[0].strip().lstrip("vV")


def _read_cargo_toml_version(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"Missing Cargo.toml file: {path}")
    with open(path, "rb") as f:
        data = tomllib.load(f)
    version = data.get("package", {}).get("version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError(f"Missing [package].version in {path}")
    return version.strip().lstrip("vV")


def _read_tauri_conf_version(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"Missing tauri.conf.json file: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    version = data.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError(f"Missing top-level 'version' in {path}")
    return version.strip().lstrip("vV")


class _UpdateStatusTitleParser(HTMLParser):
    """Extract inner text of element(s) with id='update-status-title'."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._capture_depth = 0
        self._current_chunks: list[str] = []
        self.matches: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._capture_depth > 0:
            self._capture_depth += 1
            return
        for key, value in attrs:
            if key == "id" and value == "update-status-title":
                self._capture_depth = 1
                self._current_chunks = []
                return

    def handle_endtag(self, tag: str) -> None:
        if self._capture_depth > 0:
            self._capture_depth -= 1
            if self._capture_depth == 0:
                self.matches.append("".join(self._current_chunks).strip())
                self._current_chunks = []

    def handle_data(self, data: str) -> None:
        if self._capture_depth > 0:
            self._current_chunks.append(data)


def _read_ui_html_version(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"Missing UI HTML file: {path}")
    parser = _UpdateStatusTitleParser()
    parser.feed(path.read_text(encoding="utf-8"))
    parser.close()
    if not parser.matches:
        raise ValueError(f"Missing id='update-status-title' element in {path}")
    if len(parser.matches) > 1:
        raise ValueError(
            f"Found multiple id='update-status-title' elements ({len(parser.matches)}) in {path}"
        )
    title_text = parser.matches[0]
    if title_text in UI_HTML_NEUTRAL_PLACEHOLDERS:
        return _read_plain_version_file(path.parent / "VERSION")
    found = UI_HTML_VERSION_REGEX.findall(title_text)
    if len(found) != 1:
        raise ValueError(
            f"Could not parse release version from #update-status-title text {title_text!r} in {path}"
        )
    return normalize_version(found[0])


def read_release_versions(
    repo_root: Path = REPO_ROOT,
    include_core_crate: bool = False,
) -> tuple[dict[str, str], list[str]]:
    """Read versions from all canonical release files.

    Returns (versions_by_rel_path, read_errors).
    """
    targets: list[tuple[str, Path, object]] = [
        ("VERSION", repo_root / "VERSION", _read_plain_version_file),
        (
            "desktop/ui/VERSION",
            repo_root / "desktop" / "ui" / "VERSION",
            _read_plain_version_file,
        ),
        (
            "desktop/ui/index.html",
            repo_root / "desktop" / "ui" / "index.html",
            _read_ui_html_version,
        ),
        (
            "desktop/src-tauri/Cargo.toml",
            repo_root / "desktop" / "src-tauri" / "Cargo.toml",
            _read_cargo_toml_version,
        ),
        (
            "desktop/src-tauri/tauri.conf.json",
            repo_root / "desktop" / "src-tauri" / "tauri.conf.json",
            _read_tauri_conf_version,
        ),
    ]
    if include_core_crate:
        targets.append(
            (
                "core/Cargo.toml",
                repo_root / "core" / "Cargo.toml",
                _read_cargo_toml_version,
            )
        )

    versions: dict[str, str] = {}
    errors: list[str] = []
    for label, path, reader in targets:
        try:
            versions[label] = reader(path)
        except Exception as exc:
            errors.append(f"{label}: {exc}")
    return versions, errors


def verify_release_versions(
    expected_version: str | None = None,
    repo_root: Path = REPO_ROOT,
    include_core_crate: bool = False,
) -> tuple[bool, str, dict[str, str], list[str]]:
    """Verify release metadata files match expected_version (or root VERSION if omitted).

    Returns (passed, target_version, versions_map, errors).
    """
    versions, errors = read_release_versions(
        repo_root=repo_root,
        include_core_crate=include_core_crate,
    )

    target = ""
    if expected_version is not None and expected_version.strip():
        try:
            target = normalize_version(expected_version)
        except ValueError as exc:
            errors.insert(0, str(exc))
            return False, expected_version.strip(), versions, errors
    else:
        root_ver = versions.get("VERSION")
        if not root_ver:
            errors.insert(
                0,
                "Cannot infer expected version because root VERSION could not be read.",
            )
            return False, "", versions, errors
        try:
            target = normalize_version(root_ver)
        except ValueError as exc:
            errors.insert(0, f"VERSION: {exc}")
            return False, root_ver, versions, errors

    for label, actual in versions.items():
        if actual != target:
            errors.append(f"{label}: expected '{target}', found '{actual}'")

    return len(errors) == 0, target, versions, errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify release version alignment across canonical HUGUR AI metadata files."
    )
    parser.add_argument(
        "--version",
        "-v",
        default=None,
        help="Expected release version (e.g. 1.5.4-beta.1 or v1.5.4-beta.1). Defaults to root VERSION.",
    )
    parser.add_argument(
        "--include-core-crate",
        action="store_true",
        help="Also require core/Cargo.toml [package].version to match the release version.",
    )
    parser.add_argument(
        "--repo-root",
        default=str(REPO_ROOT),
        help="Path to the repository root (default: auto-detected).",
    )

    args = parser.parse_args(argv)
    repo_root = Path(args.repo_root).resolve()

    passed, target, versions, errors = verify_release_versions(
        expected_version=args.version,
        repo_root=repo_root,
        include_core_crate=args.include_core_crate,
    )

    print("=" * 72)
    print("HUGUR AI RELEASE VERSION ALIGNMENT CHECK")
    print(f"Expected Version: {target or '(unresolved)'}")
    print(f"Include core/Cargo.toml: {args.include_core_crate}")
    print("=" * 72)
    for label, actual in versions.items():
        status = "MATCH" if actual == target else "MISMATCH"
        print(f"  [{status:8s}] {label}: {actual}")

    if not passed:
        print("\nFAIL: Release version alignment check failed:")
        for err in errors:
            print(f"  - {err}")
        return 1

    print("\nPASS: All checked release metadata files match expected version.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
