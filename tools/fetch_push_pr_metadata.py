#!/usr/bin/env python3
"""Fetch merged pull request metadata for a pushed commit via the GitHub API.

Shared helper used by CI security-gate jobs (`trust-root-guard` and
`threat-model-sync`) in `.github/workflows/windows-ci.yml` on `push` events.
Queries `/repos/{repo}/commits/{sha}/pulls`, filters for merged PRs whose
`base.ref` matches `REF_NAME`, and fails closed to empty metadata on any
HTTP, JSON, or runtime error.

Uses Python 3.12 standard library modules only.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import shlex
import urllib.request
from collections.abc import Sequence

DEFAULT_USER_AGENT = "hugur-push-pr-metadata"
DEFAULT_TIMEOUT_SECONDS = 15.0


@dataclasses.dataclass(frozen=True)
class PushPrMetadata:
    """Aggregated metadata from merged pull requests targeting a pushed ref."""

    bodies: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()
    authors: tuple[str, ...] = ()


def fetch_push_pr_metadata(
    repo: str,
    sha: str,
    ref_name: str,
    token: str,
    *,
    user_agent: str = DEFAULT_USER_AGENT,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> PushPrMetadata:
    """Query merged PRs for a commit and filter to those targeting `ref_name`.

    Fails closed by returning an empty `PushPrMetadata` on missing inputs,
    non-200 HTTP status, unexpected payload types, or any runtime exception.
    """
    repo_clean = repo.strip()
    sha_clean = sha.strip()
    ref_clean = ref_name.strip()
    token_clean = token.strip()
    if not (repo_clean and sha_clean and ref_clean and token_clean):
        return PushPrMetadata()

    url = f"https://api.github.com/repos/{repo_clean}/commits/{sha_clean}/pulls"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token_clean}",
            "Accept": "application/vnd.github+json",
            "User-Agent": user_agent.strip() or DEFAULT_USER_AGENT,
        },
    )

    bodies: list[str] = []
    labels: set[str] = set()
    authors: set[str] = set()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                pulls = json.loads(resp.read().decode("utf-8"))
                if isinstance(pulls, list):
                    for pr in pulls:
                        if not isinstance(pr, dict) or not pr.get("merged_at"):
                            continue
                        base = pr.get("base")
                        raw_base_ref = (
                            base.get("ref") if isinstance(base, dict) else None
                        )
                        base_ref = (
                            raw_base_ref.strip()
                            if isinstance(raw_base_ref, str)
                            else ""
                        )
                        if base_ref != ref_clean:
                            continue

                        raw_body = pr.get("body")
                        body = raw_body if isinstance(raw_body, str) else ""
                        if body:
                            bodies.append(body)

                        raw_labels = pr.get("labels")
                        if isinstance(raw_labels, list):
                            for item in raw_labels:
                                raw_name = (
                                    item.get("name") if isinstance(item, dict) else None
                                )
                                name = (
                                    raw_name.strip()
                                    if isinstance(raw_name, str)
                                    else ""
                                )
                                if name:
                                    labels.add(name)

                        user = pr.get("user")
                        raw_login = (
                            user.get("login") if isinstance(user, dict) else None
                        )
                        login = raw_login.strip() if isinstance(raw_login, str) else ""
                        if login:
                            authors.add(login)
    except Exception:
        bodies = []
        labels = set()
        authors = set()

    return PushPrMetadata(
        bodies=tuple(bodies),
        labels=tuple(sorted(labels)),
        authors=tuple(sorted(authors)),
    )


def format_labels(metadata: PushPrMetadata) -> str:
    """Return comma-separated sorted label names for `trust-root-guard`."""
    return ",".join(metadata.labels)


def format_shell_exports(metadata: PushPrMetadata) -> str:
    """Return shell `export` lines with `shlex.quote` for `threat-model-sync`."""
    lines: list[str] = []
    if metadata.bodies:
        lines.append(f"export PR_BODY={shlex.quote(chr(10).join(metadata.bodies))}")
    if metadata.labels:
        lines.append(f"export PR_LABELS={shlex.quote(','.join(metadata.labels))}")
    if len(metadata.authors) == 1:
        lines.append(f"export PR_AUTHOR={shlex.quote(metadata.authors[0])}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Query GitHub for merged pull request metadata associated with a pushed commit."
        )
    )
    parser.add_argument(
        "--mode",
        choices=("labels", "shell-exports"),
        required=True,
        help=(
            "Output format: 'labels' prints comma-separated sorted labels; "
            "'shell-exports' prints shlex-quoted export statements."
        ),
    )
    parser.add_argument(
        "--user-agent",
        default=DEFAULT_USER_AGENT,
        help=f"HTTP User-Agent header value (default: {DEFAULT_USER_AGENT}).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"HTTP request timeout in seconds (default: {DEFAULT_TIMEOUT_SECONDS}).",
    )
    parser.add_argument(
        "--repo",
        default=None,
        help="GitHub repository in 'owner/name' format (defaults to REPO env var).",
    )
    parser.add_argument(
        "--sha",
        default=None,
        help="Commit SHA to query (defaults to PUSH_HEAD_SHA env var).",
    )
    parser.add_argument(
        "--ref-name",
        default=None,
        help="Target branch ref name to match against base.ref (defaults to REF_NAME env var).",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="GitHub API Bearer token (defaults to GH_TOKEN env var).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = args.repo if args.repo is not None else os.environ.get("REPO", "")
    sha = args.sha if args.sha is not None else os.environ.get("PUSH_HEAD_SHA", "")
    ref_name = (
        args.ref_name if args.ref_name is not None else os.environ.get("REF_NAME", "")
    )
    token = args.token if args.token is not None else os.environ.get("GH_TOKEN", "")

    metadata = fetch_push_pr_metadata(
        repo=repo,
        sha=sha,
        ref_name=ref_name,
        token=token,
        user_agent=args.user_agent,
        timeout=args.timeout,
    )
    if args.mode == "labels":
        print(format_labels(metadata))
    else:
        exports = format_shell_exports(metadata)
        if exports:
            print(exports)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
