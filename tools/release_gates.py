#!/usr/bin/env python3
"""Release gate verifiers for HUGUR AI (commit CI checks and version alignment).

Used by `.github/workflows/release.yml` (verify-and-build job) and local release
preflight scripts (`tools/publish_release.py`) to fail closed when:
  1. Required branch CI check runs (`python-research`, `rust-core`, `linux-portability`)
     did not complete with `conclusion == "success"` on the exact target commit SHA.
  2. Version metadata across `VERSION`, `desktop/ui/VERSION`,
     `desktop/src-tauri/Cargo.toml`, and `desktop/src-tauri/tauri.conf.json`
     is missing, malformed, or misaligned.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Iterable

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parent.parent

REQUIRED_CI_CHECKS: tuple[str, ...] = (
    "python-research",
    "rust-core",
    "linux-portability",
)

PER_PAGE = 100
MAX_PAGES = 50


def read_release_versions(repo_root: Path = REPO_ROOT) -> dict[str, str]:
    """Read and parse versions from all four canonical release metadata files."""
    versions: dict[str, str] = {}

    root_version_path = repo_root / "VERSION"
    if not root_version_path.is_file():
        raise FileNotFoundError(f"Missing release version file: {root_version_path}")
    root_lines = root_version_path.read_text(encoding="utf-8").splitlines()
    root_ver = root_lines[0].strip() if root_lines else ""
    if not root_ver:
        raise ValueError(f"Empty version in {root_version_path}")
    versions["VERSION"] = root_ver

    ui_version_path = repo_root / "desktop" / "ui" / "VERSION"
    if not ui_version_path.is_file():
        raise FileNotFoundError(f"Missing release version file: {ui_version_path}")
    ui_lines = ui_version_path.read_text(encoding="utf-8").splitlines()
    ui_ver = ui_lines[0].strip() if ui_lines else ""
    if not ui_ver:
        raise ValueError(f"Empty version in {ui_version_path}")
    versions["desktop/ui/VERSION"] = ui_ver

    cargo_path = repo_root / "desktop" / "src-tauri" / "Cargo.toml"
    if not cargo_path.is_file():
        raise FileNotFoundError(f"Missing Cargo manifest: {cargo_path}")
    cargo_data = tomllib.loads(cargo_path.read_text(encoding="utf-8"))
    cargo_ver = str(cargo_data.get("package", {}).get("version", "")).strip()
    if not cargo_ver:
        raise ValueError(f"Missing [package].version in {cargo_path}")
    versions["desktop/src-tauri/Cargo.toml"] = cargo_ver

    tauri_conf_path = repo_root / "desktop" / "src-tauri" / "tauri.conf.json"
    if not tauri_conf_path.is_file():
        raise FileNotFoundError(f"Missing Tauri config: {tauri_conf_path}")
    tauri_data = json.loads(tauri_conf_path.read_text(encoding="utf-8"))
    tauri_ver = str(tauri_data.get("version", "")).strip()
    if not tauri_ver:
        raise ValueError(f"Missing top-level 'version' in {tauri_conf_path}")
    versions["desktop/src-tauri/tauri.conf.json"] = tauri_ver

    return versions


def check_version_alignment(
    repo_root: Path = REPO_ROOT,
    expected_version: str | None = None,
) -> dict[str, str]:
    """Validate that all four release files declare the exact same version (and match expected_version if given)."""
    versions = read_release_versions(repo_root)
    target = expected_version.strip().lstrip("vV") if expected_version else versions["VERSION"]
    if not target:
        raise ValueError("Expected release version cannot be empty")

    mismatches = [
        f"  - {rel_path}: found '{found}', expected '{target}'"
        for rel_path, found in versions.items()
        if found != target
    ]
    if mismatches:
        raise ValueError(
            "Release version mismatch across metadata files:\n" + "\n".join(mismatches)
        )
    return versions


def _default_fetch_json(url: str, token: str) -> dict[str, object]:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "hugur-release-gates",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"GitHub Checks API HTTP {exc.code} for {url}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"GitHub Checks API network error for {url}: {exc}") from exc

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"GitHub Checks API returned invalid JSON for {url}: {exc}") from exc

    if not isinstance(payload, dict):
        raise RuntimeError(f"GitHub Checks API returned non-object payload for {url}")
    return payload


def verify_commit_checks(
    repo: str,
    sha: str,
    token: str,
    required_checks: Iterable[str] = REQUIRED_CI_CHECKS,
    api_base: str = "https://api.github.com",
    fetch_json: Callable[[str, str], dict[str, object]] | None = None,
) -> dict[str, dict[str, object]]:
    """Query paginated GitHub check runs for `sha` and fail closed unless all required checks succeeded."""
    repo = repo.strip()
    sha = sha.strip()
    token = token.strip()
    if not repo or "/" not in repo:
        raise ValueError(f"Invalid GitHub repository '{repo}' (expected 'owner/repo')")
    if not sha:
        raise ValueError("Commit SHA is required to verify CI check runs")
    if not token:
        raise ValueError("GITHUB_TOKEN is required to query the GitHub Checks API")

    required_list = list(required_checks)
    if not required_list:
        raise ValueError("At least one required check name must be specified")

    fetcher = fetch_json or _default_fetch_json
    base = api_base.rstrip("/")
    encoded_sha = urllib.parse.quote(sha, safe="")

    all_runs: list[dict[str, object]] = []
    total_count: int | None = None
    page = 1
    truncated = False

    while True:
        if page > MAX_PAGES:
            truncated = True
            break
        url = f"{base}/repos/{repo}/commits/{encoded_sha}/check-runs?per_page={PER_PAGE}&page={page}"
        payload = fetcher(url, token)

        batch = payload.get("check_runs")
        if not isinstance(batch, list):
            raise RuntimeError(
                f"GitHub Checks API response missing 'check_runs' list on page {page}"
            )
        if total_count is None and isinstance(payload.get("total_count"), int):
            total_count = payload["total_count"]

        for item in batch:
            if isinstance(item, dict):
                all_runs.append(item)

        if len(batch) < PER_PAGE:
            break
        if total_count is not None and len(all_runs) >= total_count:
            break
        page += 1

    if truncated:
        raise RuntimeError(
            f"Aborted Checks API pagination after {MAX_PAGES} pages ({len(all_runs)} runs); failing closed."
        )

    latest_by_name: dict[str, dict[str, object]] = {}
    for run in all_runs:
        name = str(run.get("name", "")).strip()
        if not name:
            continue
        run_id = run.get("id", 0)
        run_id_int = run_id if isinstance(run_id, int) else 0
        prev = latest_by_name.get(name)
        prev_id_int = prev.get("id", -1) if isinstance(prev, dict) and isinstance(prev.get("id"), int) else -1
        if prev is None or run_id_int >= prev_id_int:
            latest_by_name[name] = run

    failures: list[str] = []
    verified: dict[str, dict[str, object]] = {}

    for check_name in required_list:
        run = latest_by_name.get(check_name)
        if run is None:
            failures.append(f"  - {check_name}: MISSING (no check run recorded for commit {sha[:12]})")
            continue
        status = run.get("status")
        conclusion = run.get("conclusion")
        if status != "completed" or conclusion != "success":
            failures.append(
                f"  - {check_name}: status={status!r}, conclusion={conclusion!r} "
                f"(expected status='completed', conclusion='success')"
            )
            continue
        verified[check_name] = run

    if failures:
        raise RuntimeError(
            f"Commit {sha} in {repo} failed required CI check gate:\n"
            + "\n".join(failures)
            + "\nEnsure branch CI (.github/workflows/windows-ci.yml) completed on this commit before releasing."
        )

    return verified


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="HUGUR AI release gate verifier.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    ver_parser = subparsers.add_parser(
        "check-versions",
        help="Verify version alignment across all four release metadata files.",
    )
    ver_parser.add_argument(
        "--expected",
        default=None,
        help="Expected release version (optional; defaults to root VERSION).",
    )
    ver_parser.add_argument(
        "--repo-root",
        default=str(REPO_ROOT),
        help="Repository root path.",
    )

    ci_parser = subparsers.add_parser(
        "check-ci",
        help="Verify required GitHub Actions check runs succeeded on the target commit SHA.",
    )
    ci_parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY", ""),
        help="GitHub repository in 'owner/repo' format (default: $GITHUB_REPOSITORY).",
    )
    ci_parser.add_argument(
        "--sha",
        default=os.environ.get("GITHUB_SHA", ""),
        help="Target commit SHA (default: $GITHUB_SHA).",
    )
    ci_parser.add_argument(
        "--api-base",
        default=os.environ.get("GITHUB_API_URL", "https://api.github.com"),
        help="GitHub REST API base URL.",
    )
    ci_parser.add_argument(
        "--required-check",
        action="append",
        dest="required_checks",
        help="Required check run name (repeatable; defaults to python-research, rust-core, linux-portability).",
    )

    args = parser.parse_args(argv)

    try:
        if args.command == "check-versions":
            versions = check_version_alignment(Path(args.repo_root), args.expected)
            print("[OK] Release version alignment verified:")
            for rel_path, ver in versions.items():
                print(f"  - {rel_path}: {ver}")
            return 0

        if args.command == "check-ci":
            token = os.environ.get("GITHUB_TOKEN", "")
            required = tuple(args.required_checks) if args.required_checks else REQUIRED_CI_CHECKS
            results = verify_commit_checks(
                repo=args.repo,
                sha=args.sha,
                token=token,
                required_checks=required,
                api_base=args.api_base,
            )
            print(f"[OK] Required CI checks passed on {args.repo}@{args.sha[:12]}:")
            for name, run in results.items():
                print(f"  - {name}: status={run.get('status')}, conclusion={run.get('conclusion')} (id={run.get('id')})")
            return 0
    except Exception as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
