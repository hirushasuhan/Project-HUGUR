#!/usr/bin/env python3
"""Sync a bounded GitHub PR review snapshot to the configured Stitch Loop workspace.

Only PR identifiers, commit IDs, counts, check conclusions, and hashed file
overlaps leave GitHub. PR text, patches, comments, logs, and credentials do not.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO = "hirushasuhan/Project-HUGUR"
WORKSPACE = "533bd69c-848b-46c9-a532-6daf30067a80"
DATA_SOURCE = "hugur-github-pr-review-v1"
LOOP_ID = "FIQQU6jQ5KU"
MAX_PRS = 100
MAX_FILES = 100
MAX_OVERLAPS = 100
MAX_CLI_JSON_CHARS = 20_000
PRS_PER_CONTEXT = 20
TIMEOUT = 30
REPO_ROOT = Path(__file__).resolve().parent.parent


def github_token() -> str:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        return token
    result = subprocess.run(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        text=True,
        capture_output=True,
        timeout=TIMEOUT,
        check=False,
    )
    if result.returncode:
        raise RuntimeError("GitHub authentication unavailable")
    for line in result.stdout.splitlines():
        if line.startswith("password="):
            return line.partition("=")[2]
    raise RuntimeError("GitHub authentication unavailable")


def github_get(path: str, token: str) -> Any:
    request = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/{path}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "hugur-stitch-pr-review-sync",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return json.load(response)


def file_key(path: str) -> str:
    """Keep overlap evidence without exporting repository file names."""
    return hashlib.sha256(path.encode("utf-8")).hexdigest()[:16]


def review_snapshot(token: str) -> dict[str, Any]:
    prs: list[dict[str, Any]] = []
    for page in range(1, 3):
        batch = github_get(f"pulls?state=open&per_page=100&page={page}", token)
        if not isinstance(batch, list):
            raise ValueError("GitHub returned an invalid PR list")
        prs.extend(batch)
        if len(batch) < 100:
            break
    truncated = len(prs) > MAX_PRS
    prs = prs[:MAX_PRS]
    records: list[dict[str, Any]] = []
    file_sets: dict[int, set[str]] = {}
    for pr in prs:
        number = pr["number"]
        if not isinstance(number, int) or number <= 0:
            raise ValueError("Invalid PR number")
        sha = pr["head"]["sha"]
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError("Invalid PR head SHA")
        detail = github_get(f"pulls/{number}", token)
        files = github_get(f"pulls/{number}/files?per_page={MAX_FILES}", token)
        runs = github_get(f"actions/runs?head_sha={sha}&per_page=100", token)
        if not isinstance(files, list) or not isinstance(runs, dict):
            raise ValueError("GitHub returned invalid PR detail data")
        keys = {file_key(item["filename"]) for item in files}
        file_sets[number] = keys
        workflows = {}
        for run in runs.get("workflow_runs", []):
            name = run.get("name")
            if name in ("Windows CI", "Desktop CI") and name not in workflows:
                workflows[name] = {
                    "status": run.get("status"),
                    "conclusion": run.get("conclusion"),
                    "run_id": run.get("id"),
                }
        records.append(
            {
                "number": number,
                "head_sha": sha,
                "draft": bool(pr.get("draft")),
                "mergeable_state": detail.get("mergeable_state"),
                "changed_file_count": detail.get("changed_files"),
                "files_sampled": len(files),
                "file_sample_truncated": len(files) == MAX_FILES,
                "additions": detail.get("additions"),
                "deletions": detail.get("deletions"),
                "workflows": workflows,
            }
        )
    overlaps = []
    for i, left in enumerate(records):
        for right in records[i + 1 :]:
            shared = file_sets[left["number"]] & file_sets[right["number"]]
            if shared:
                overlaps.append(
                    {
                        "prs": [left["number"], right["number"]],
                        "shared_file_count": len(shared),
                    }
                )
    overlaps.sort(key=lambda item: item["shared_file_count"], reverse=True)
    overlap_truncated = len(overlaps) > MAX_OVERLAPS
    return {
        "snapshot_at": datetime.now(timezone.utc).isoformat(),
        "repository": REPO,
        "open_pr_count_sampled": len(records),
        "pr_list_truncated": truncated,
        "prs": records,
        "file_overlaps": overlaps[:MAX_OVERLAPS],
        "overlap_truncated": overlap_truncated,
        "note": "File overlap is a review hint, not proof of duplicate implementation.",
    }


def context_batches(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    records = snapshot["prs"]
    batches = []
    for offset in range(0, max(1, len(records)), PRS_PER_CONTEXT):
        chunk = records[offset : offset + PRS_PER_CONTEXT]
        numbers = {record["number"] for record in chunk}
        batches.append(
            {
                **snapshot,
                "batch_index": len(batches),
                "batch_size": len(chunk),
                "batch_count": (len(records) + PRS_PER_CONTEXT - 1) // PRS_PER_CONTEXT
                or 1,
                "prs": chunk,
                "file_overlaps": [
                    item
                    for item in snapshot["file_overlaps"]
                    if item["prs"][0] in numbers
                ],
            }
        )
    return batches


def context_payload(snapshot: dict[str, Any], batch_index: int = 0) -> dict[str, Any]:
    return {
        "dataSource": f"{DATA_SOURCE}-batch-{batch_index}",
        "description": (
            "Rolling HUGUR GitHub open-PR metadata for review triage; "
            "no PR text, diffs, logs, file paths, or credentials"
        ),
        "schema": (
            "json: {snapshot_at: string, repository: string, prs: object[], "
            "file_overlaps: object[]}"
        ),
        "annotations": {"project": "hugur-ai", "stream": "pr-review"},
        "expireTime": (datetime.now(timezone.utc) + timedelta(hours=48)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
        "data": snapshot,
    }


def stitch_command() -> list[str]:
    cmd = shutil.which("stitch.cmd")
    if cmd:
        cmd_dir = Path(cmd).resolve().parent
        script = cmd_dir / "node_modules" / "@google" / "stitch" / "dist" / "stitch.js"
        node = shutil.which("node")
        if script.is_file() and node:
            return [node, str(script)]
        return [cmd]
    binary = shutil.which("stitch")
    if binary:
        return [binary]
    raise RuntimeError("Stitch CLI is unavailable")


def stitch_run(args: list[str]) -> dict[str, Any]:
    try:
        result = subprocess.run(
            [*stitch_command(), *args],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
            timeout=TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Stitch CLI timed out") from exc
    if result.returncode:
        raise RuntimeError("Stitch CLI request failed")
    try:
        response = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Stitch CLI returned invalid JSON") from exc
    if response.get("success") is False:
        raise RuntimeError("Stitch CLI request was rejected")
    return response


def find_context_id(workspace: str, batch_index: int = 0) -> str | None:
    result = stitch_run(
        ["find", "contexts", "-w", workspace, "--limit", "100", "--json"]
    )
    matches = [
        item["id"]
        for item in result.get("data", {}).get("items", [])
        if item.get("dataSource") == f"{DATA_SOURCE}-batch-{batch_index}"
    ]
    if len(matches) > 1:
        raise RuntimeError(
            "Multiple PR review contexts exist; resolve duplicates first"
        )
    return matches[0] if matches else None


def sync(
    snapshot: dict[str, Any], workspace: str, dry_run: bool, batch_index: int = 0
) -> str:
    payload = json.dumps(context_payload(snapshot, batch_index), separators=(",", ":"))
    if len(payload) > MAX_CLI_JSON_CHARS:
        raise ValueError("PR review snapshot exceeds the bounded CLI payload size")
    context_id = None if dry_run else find_context_id(workspace, batch_index)
    command = ["edit", "context", context_id] if context_id else ["create", "context"]
    command.extend(["-w", workspace, "--json", payload])
    if dry_run:
        command.append("--dry-run")
    response = stitch_run(command)
    if dry_run:
        return "dry-run validated"
    data = response.get("data", {})
    return str(data.get("id") or context_id or "created")


def request_insights(workspace: str, dry_run: bool) -> None:
    command = ["generate", "insight", "-w", workspace, "--loop", LOOP_ID]
    stitch_run([*command, "--dry-run"])
    if not dry_run:
        stitch_run([*command, "--json"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default=WORKSPACE)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--generate-insights", action="store_true")
    args = parser.parse_args(argv)
    if args.workspace != WORKSPACE:
        parser.error("--workspace must be the configured HUGUR Stitch workspace")
    try:
        snapshot = review_snapshot(github_token())
        results = []
        for batch in context_batches(snapshot):
            index = batch["batch_index"]
            if not args.dry_run:
                sync(batch, args.workspace, True, index)
            results.append(sync(batch, args.workspace, args.dry_run, index))
        if args.generate_insights:
            request_insights(args.workspace, args.dry_run)
    except (RuntimeError, ValueError, KeyError, urllib.error.URLError) as exc:
        print(f"PR review sync failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"PR review sync: {len(results)} contexts, "
        f"{snapshot['open_pr_count_sampled']} PRs; {', '.join(results)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
