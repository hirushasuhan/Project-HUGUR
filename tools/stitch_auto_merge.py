"""Fail-closed Stitch integration pilot. Never check out or execute PR code."""

import json
import os
import re
import subprocess
import sys
from urllib.parse import urlencode

REPO = "hirushasuhan/Project-HUGUR"
AUTHOR = "google-labs-stitch[bot]"
REVIEWER = "chatgpt-codex-connector[bot]"
SAFE_PATHS = {"README.md", "docs/ROADMAP.md"}
REQUIRED = {
    "linux-portability", "python-research", "rust-core", "ci-gate",
    "Desktop CI Gate", "packaging-ci",
}
WORKFLOWS = {
    ".github/workflows/windows-ci.yml": {
        "python-lint", "trust-root-guard", "threat-model-sync", "python-research",
        "rust-core", "linux-portability", "packaging-ci", "ci-gate",
    },
    ".github/workflows/desktop-ci.yml": {
        "Evaluate Desktop Path Filters", "Desktop CI Gate",
    },
}
SHA = re.compile(r"[0-9a-f]{40}")
SUMMARY = re.compile(r"<!-- codex-review-state:v1 (\{[^\n]*\}) -->")


class Blocked(Exception):
    """An absent or unsafe signal."""


def require(condition, reason):
    if not condition:
        raise Blocked(reason)


def api(path, **params):
    query = urlencode(params)
    target = f"repos/{REPO}" + (f"/{path}" if path else "")
    target += f"?{query}" if query else ""
    return call(["gh", "api", target])


def call(command):
    result = subprocess.run(
        command, capture_output=True, text=True, encoding="utf-8",
        timeout=45, check=False,
    )
    if result.returncode:
        raise Blocked("GitHub API request failed; verify scoped token and access")
    return json.loads(result.stdout)


def pages(path, key=None, **params):
    """Bound requests and fail rather than silently truncate."""
    result = []
    for page in range(1, 11):
        response = api(path, per_page=100, page=page, **params)
        items = response[key] if key else response
        require(isinstance(items, list), "unexpected GitHub list response")
        result.extend(items)
        if len(items) < 100:
            return result
    raise Blocked("pagination limit reached")


def validate_environment():
    env = api("environments/stitch-integration")
    policy = env.get("deployment_branch_policy") or {}
    require(policy.get("custom_branch_policies") is True
            and policy.get("protected_branches") is False,
            "integration environment must use exact branch restrictions")
    rules = pages("environments/stitch-integration/deployment-branch-policies",
                  "branch_policies")
    require(len(rules) == 1 and rules[0].get("name") == "master"
            and rules[0].get("type") == "branch",
            "environment must allow only master branch")


def validate_file_modes(sha, names):
    tree_sha = api(f"git/commits/{sha}")["tree"]["sha"]
    tree = api(f"git/trees/{tree_sha}", recursive=1)
    require(tree.get("truncated") is False, "incomplete Git tree")
    entries = {entry["path"]: entry for entry in tree["tree"]}
    require(all(entries.get(name, {}).get("mode") == "100644"
                and entries.get(name, {}).get("type") == "blob" for name in names),
            "non-regular documentation file")


def validate_protection(p):
    status = p.get("required_status_checks") or {}
    reviews = p.get("required_pull_request_reviews") or {}
    require(status.get("strict") is True, "strict CI missing")
    checks = {c.get("context"): c.get("app_id") for c in status.get("checks", [])}
    require(REQUIRED <= checks.keys(), "required checks missing")
    require(all(checks[name] == 15368 for name in REQUIRED), "unexpected required check source")
    require(all(isinstance(v, int) and v > 0 for v in checks.values()),
            "checks must pin their GitHub App")
    require(p.get("enforce_admins", {}).get("enabled") is True,
            "admin enforcement missing")
    require(reviews.get("required_approving_review_count", 0) >= 1
            and reviews.get("dismiss_stale_reviews") is True,
            "independent approval or stale-review dismissal missing")
    require(p.get("required_conversation_resolution", {}).get("enabled") is True,
            "conversation resolution missing")
    require(p.get("allow_force_pushes", {}).get("enabled") is False
            and p.get("allow_deletions", {}).get("enabled") is False,
            "unsafe branch permissions")
    require(not any((reviews.get("bypass_pull_request_allowances") or {}).values()),
            "review bypass configured")
    return checks


def validate_scope(pr, files, master):
    require(pr.get("state") == "open" and pr.get("draft") is False, "not open/ready")
    require(pr.get("user", {}).get("login") == AUTHOR, "not Stitch")
    base = pr.get("base", {})
    head = pr.get("head", {})
    require(base.get("ref") == "master" and base.get("sha") == master,
            "outdated base")
    require(head.get("repo", {}).get("full_name") == REPO
            and SHA.fullmatch(head.get("sha", "")), "untrusted head")
    require(pr.get("mergeable") is True and pr.get("mergeable_state") == "clean",
            "merge state not clean")
    require(0 < len(files) <= 2 and len(files) == pr.get("changed_files"),
            "not a complete small diff")
    for f in files:
        require(f.get("filename") in SAFE_PATHS and f.get("status") == "modified"
                and isinstance(f.get("patch"), str) and f["patch"],
                "outside documentation pilot or missing patch")
        require(len(f["patch"]) <= 12_000, "patch too large")
        require(sum(l.startswith("+") for l in f["patch"].splitlines()) == f.get("additions")
                and sum(l.startswith("-") for l in f["patch"].splitlines()) == f.get("deletions"),
                "incomplete patch")
        # Do not allow changes to executable snippets, HTML or embedded links.
        modified = [line[1:] for line in f["patch"].splitlines()
                    if line.startswith(("+", "-"))]
        require(not any(re.search(r"```|~~~|https?://|<|>|\]\(", line)
                        for line in modified), "complex Markdown requires review")
    require(sum(f.get("changes", 1000) for f in files) <= 100,
            "diff exceeds pilot limit")


def validate_codex(comments, head):
    trusted = [c for c in comments if c.get("user", {}).get("login") == REVIEWER
               and c.get("user", {}).get("type") == "Bot"]
    summaries = [c for c in trusted
                 if "<!-- codex-pull-request-review-summary -->" in c.get("body", "")]
    require(len(summaries) == 1, "missing/ambiguous Codex summary")
    match = SUMMARY.search(summaries[0]["body"])
    require(match is not None, "unrecognized Codex summary format")
    state = json.loads(match.group(1))
    for name in ("code_review", "security_review"):
        entry = state.get(name, {})
        require(entry.get("commit_sha") == head and entry.get("status") == "completed",
                "Codex review pending or stale")
        require(entry.get("has_unresolved_findings") is not True
                and entry.get("has_any_findings") is not True, "Codex reported findings")
    require(state["code_review"].get("has_any_findings") is False
            and state["code_review"].get("has_unresolved_findings") is False,
            "code review verdict not explicit")
    sec = state["security_review"]
    if sec.get("has_any_findings") is not False or sec.get("has_unresolved_findings") is not False:
        # Observed connector format uses null even after a clean security review.
        # Require the explicit same-commit bot receipt; never infer from silence.
        receipts = [c for c in trusted
                    if "<!-- codex-review-receipt:v1 -->" in c.get("body", "")
                    and "Codex Security Review" in c["body"]
                    and "Security review completed. No security issues were found in this pull request." in c["body"]
                    and f"**Reviewed commit:** `{head[:10]}`" in c["body"]]
        require(len(receipts) == 1, "no explicit security review receipt")


def validate_checks(runs, checks, head, master, number):
    for name, app_id in checks.items():
        matching = [r for r in runs if r.get("name") == name
                    and r.get("app", {}).get("id") == app_id
                    and r.get("head_sha") == head]
        require(len(matching) == 1 and matching[0].get("status") == "completed"
                and matching[0].get("conclusion") == "success",
                f"required check not uniquely successful: {name}")
    workflows = pages("actions/runs", "workflow_runs", head_sha=head, event="pull_request")
    for path, required_jobs in WORKFLOWS.items():
        matches = [w for w in workflows if w.get("path", "").split("@")[0] == path
                   and w.get("head_sha") == head
                   and any(p.get("number") == number
                           and p.get("base", {}).get("sha") == master
                           and p.get("head", {}).get("sha") == head
                           for p in w.get("pull_requests", []))]
        require(bool(matches), f"missing exact candidate workflow: {path}")
        w = max(matches, key=lambda x: x["id"])
        require(w.get("status") == "completed" and w.get("conclusion") == "success",
                f"workflow not successful: {path}")
        jobs = pages(f"actions/runs/{w['id']}/jobs", "jobs", filter="latest")
        for name in required_jobs:
            j = [x for x in jobs if x.get("name") == name]
            require(len(j) == 1 and j[0].get("conclusion") == "success"
                    and j[0].get("status") == "completed", f"job incomplete: {name}")
        require(all(j.get("conclusion") in ("success", "skipped") for j in jobs),
                "workflow includes failed/pending jobs")


def candidate(number, master, checks):
    pr = api(f"pulls/{number}")
    files = pages(f"pulls/{number}/files")
    validate_scope(pr, files, master)
    head = pr["head"]["sha"]
    comparison = api(f"compare/{master}...{head}")
    require(comparison.get("behind_by") == 0
            and comparison.get("merge_base_commit", {}).get("sha") == master,
            "head missing current master")
    names = {f["filename"] for f in files}
    validate_file_modes(master, names)
    validate_file_modes(head, names)
    for other in pages("pulls", state="open", base="master"):
        if other["number"] == number:
            continue
        other_files = pages(f"pulls/{other['number']}/files")
        require(not names.intersection(f.get("filename") for f in other_files),
                "overlap with another open PR")
    validate_codex(pages(f"issues/{number}/comments"), head)
    # GitHub's clean merge state and strict protection enforce the independent review.
    # Also insist on explicit current-commit approval by a non-author human.
    reviews = pages(f"pulls/{number}/reviews")
    latest = {}
    for r in sorted(reviews, key=lambda x: x["id"]):
        if r.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[r.get("user", {}).get("login")] = r
    require(not any(r["state"] == "CHANGES_REQUESTED" for r in latest.values()),
            "changes requested")
    require(any(r["state"] == "APPROVED" and r.get("commit_id") == head
                and r.get("user", {}).get("type") == "User"
                and r["user"]["login"] != AUTHOR for r in latest.values()),
            "independent human approval missing")
    statuses = pages(f"commits/{head}/statuses")
    require(all(s.get("state") == "success" for s in statuses), "non-green commit status")
    runs = pages(f"commits/{head}/check-runs", "check_runs", filter="latest")
    validate_checks(runs, checks, head, master, number)
    return head


def main():
    require(os.getenv("GITHUB_REPOSITORY") == REPO
            and os.getenv("GITHUB_REF") == "refs/heads/master", "untrusted execution ref")
    validate_environment()
    repo = api("")
    require(repo.get("allow_squash_merge") is True, "squash merging disabled")
    protection = api("branches/master/protection")
    checks = validate_protection(protection)
    master = api("branches/master")["commit"]["sha"]
    require(SHA.fullmatch(master) and os.getenv("GITHUB_SHA") == master, "workflow snapshot is not current master")
    enabled = os.getenv("HUGUR_STITCH_AUTOMERGE_ENABLED") == "true"
    for pr in pages("pulls", state="open", base="master"):
        if pr.get("draft") or pr.get("user", {}).get("login") != AUTHOR:
            continue
        number = pr["number"]
        try:
            head = candidate(number, master, checks)
        except Blocked as exc:
            print(f"PR #{number}: HOLD — {exc}")
            continue
        if not enabled:
            print(f"PR #{number}: DRY RUN — eligible head {head}; no merge")
            return
        require(api("branches/master")["commit"]["sha"] == master,
                "master changed during scan")
        validate_environment()
        require(api("branches/master/protection") == protection, "protection changed")
        require(candidate(number, master, checks) == head, "head changed")
        require(api("branches/master")["commit"]["sha"] == master,
                "master changed before merge")
        result = call(["gh", "api", "--method", "PUT", f"repos/{REPO}/pulls/{number}/merge",
                       "-f", f"sha={head}", "-f", "merge_method=squash"])
        require(result.get("merged") is True, "GitHub did not merge")
        merged_pr = api(f"pulls/{number}")
        require(merged_pr.get("merged") is True and merged_pr.get("merge_commit_sha") == result.get("sha"),
                "merge result could not be confirmed")
        print(f"PR #{number}: merged head {head}; merge SHA {result.get('sha')}")
        print(f"master now {api('branches/master')['commit']['sha']}")
        return
    print("No eligible Stitch PR")


if __name__ == "__main__":
    try:
        main()
    except (Blocked, KeyError, TypeError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"Stopped without further merge: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
