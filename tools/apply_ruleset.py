#!/usr/bin/env python3
"""Idempotent GitHub Repository Ruleset Applicator for Project-HUGUR.

Previews or applies the committed ruleset specification in
`.github/rulesets/master-ci-gate.json` to a GitHub repository, and optionally
removes legacy branch protection across target branches
(`branches/<branch>/protection`).

Safety invariants:
- Uses Python 3.12 standard library modules only.
- Validates that API requests only target `https://api.github.com`.
- Defaults to dry-run mode: never issues POST, PUT, or DELETE requests unless
  `--apply` is explicitly passed on the command line.
- Intended for interactive maintainer execution with a short-lived personal or
  fine-grained token (`Administration: Read and write`). Never store an admin
  write token as a persistent CI secret.
"""

from __future__ import annotations

import argparse
import dataclasses
import difflib
import json
import os
import sys
import urllib.parse
from collections.abc import Sequence
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import check_ruleset_drift as drift  # noqa: E402

DEFAULT_SPEC_PATH = REPO_ROOT / ".github" / "rulesets" / "master-ci-gate.json"
DEFAULT_API_BASE = drift.DEFAULT_API_BASE
ALLOWED_API_HOSTS = drift.ALLOWED_API_HOSTS
_validate_api_base = drift._validate_api_base
_parse_repo = drift._parse_repo
SPEC_PAYLOAD_KEYS: tuple[str, ...] = (
    "name",
    "target",
    "enforcement",
    "conditions",
    "rules",
    "bypass_actors",
)


@dataclasses.dataclass(frozen=True)
class ApplyPlan:
    ruleset_action: str  # "create", "update", or "noop"
    existing_ruleset_id: Any
    drifts: tuple[str, ...]
    diff_text: str
    legacy_protection_present: bool
    legacy_action: str  # "delete", "absent", or "skip"
    applied: bool
    legacy_branch_actions: dict[str, str] = dataclasses.field(default_factory=dict)
    post_apply_audit: drift.DriftAuditResult | None = None


def _github_request_json(
    method: str,
    url: str,
    token: str,
    payload: dict[str, Any] | None = None,
    timeout: int = 20,
    allow_404: bool = False,
) -> tuple[int, Any]:
    """Perform an HTTPS GitHub REST API request with strict host/scheme validation."""
    return drift._github_request_json(
        method,
        url,
        token=token,
        payload=payload,
        timeout=timeout,
        allow_404=allow_404,
        allow_empty_body=True,
        user_agent="Project-HUGUR-Ruleset-Apply",
    )


def build_ruleset_payload(spec: dict[str, Any]) -> dict[str, Any]:
    """Extract and validate the canonical GitHub ruleset payload from spec."""
    missing = [key for key in SPEC_PAYLOAD_KEYS if key not in spec]
    if missing:
        raise ValueError(f"Ruleset spec is missing required field(s): {missing}")
    return {key: spec[key] for key in SPEC_PAYLOAD_KEYS}


def _canonical_json_lines(obj: dict[str, Any]) -> list[str]:
    return json.dumps(obj, indent=2, sort_keys=True).splitlines(keepends=True)


def _extract_comparable_subset(ruleset: dict[str, Any]) -> dict[str, Any]:
    return {key: ruleset.get(key) for key in SPEC_PAYLOAD_KEYS if key in ruleset}


def find_matching_ruleset(
    live_rulesets: Sequence[dict[str, Any]], spec: dict[str, Any]
) -> dict[str, Any] | None:
    """Locate an existing branch ruleset matching the spec name (and target)."""
    expected_name = spec.get("name")
    expected_target = spec.get("target", "branch")
    for item in live_rulesets:
        if (
            isinstance(item, dict)
            and item.get("target") == expected_target
            and item.get("name") == expected_name
        ):
            return item
    return None


def compute_diff_text(existing: dict[str, Any] | None, payload: dict[str, Any]) -> str:
    """Return a unified diff preview between existing live ruleset and desired payload."""
    before_lines = (
        _canonical_json_lines(_extract_comparable_subset(existing))
        if existing is not None
        else []
    )
    after_lines = _canonical_json_lines(payload)
    return "".join(
        difflib.unified_diff(
            before_lines,
            after_lines,
            fromfile="live-ruleset" if existing is not None else "/dev/null",
            tofile="spec-ruleset",
        )
    )


def apply_ruleset(
    *,
    repo: str,
    spec: dict[str, Any],
    token: str,
    apply: bool = False,
    remove_legacy_protection: bool = False,
    legacy_branch: str | None = None,
    legacy_branches: Sequence[str] | None = None,
    api_base: str = DEFAULT_API_BASE,
    timeout: int = 20,
) -> ApplyPlan:
    """Preview or apply the ruleset spec and optionally delete legacy branch protection."""
    owner, name = _parse_repo(repo)
    base = _validate_api_base(api_base)
    payload = build_ruleset_payload(spec)
    repo_prefix = f"{base}/repos/{urllib.parse.quote(owner)}/{urllib.parse.quote(name)}"

    if legacy_branches is not None:
        raw_legacy_branches: Sequence[str] | None = legacy_branches
    elif legacy_branch is not None:
        raw_legacy_branches = [legacy_branch]
    else:
        raw_legacy_branches = None
    resolved_legacy_branches = drift._resolve_legacy_branches(raw_legacy_branches, spec)

    live_rulesets = drift.fetch_live_rulesets(
        repo=repo, token=token, api_base=base, timeout=timeout
    )
    existing = find_matching_ruleset(live_rulesets, payload)

    if existing is None:
        ruleset_action = "create"
        existing_id: Any = None
        drifts: tuple[str, ...] = ()
        diff_text = compute_diff_text(None, payload)
    else:
        existing_id = existing.get("id")
        detected_drifts = drift.compare_ruleset_against_spec(existing, payload)
        drifts = tuple(detected_drifts)
        diff_text = compute_diff_text(existing, payload)
        ruleset_action = "update" if detected_drifts else "noop"

    legacy_branch_actions: dict[str, str] = {}
    if remove_legacy_protection:
        for branch in resolved_legacy_branches:
            legacy_obj = drift.fetch_legacy_branch_protection(
                repo=repo,
                token=token,
                branch=branch,
                api_base=base,
                timeout=timeout,
            )
            legacy_branch_actions[branch] = (
                "delete" if legacy_obj is not None else "absent"
            )
        legacy_present = any(
            action == "delete" for action in legacy_branch_actions.values()
        )
        legacy_action = "delete" if legacy_present else "absent"
    else:
        legacy_branch_actions = {branch: "skip" for branch in resolved_legacy_branches}
        legacy_present = False
        legacy_action = "skip"

    post_apply_audit: drift.DriftAuditResult | None = None
    if apply:
        if ruleset_action == "create":
            _github_request_json(
                "POST",
                f"{repo_prefix}/rulesets",
                token=token,
                payload=payload,
                timeout=timeout,
            )
        elif ruleset_action == "update":
            if existing_id is None:
                raise RuntimeError(
                    "Matched existing ruleset is missing an 'id'; cannot update."
                )
            _github_request_json(
                "PUT",
                f"{repo_prefix}/rulesets/{urllib.parse.quote(str(existing_id))}",
                token=token,
                payload=payload,
                timeout=timeout,
            )
        if remove_legacy_protection:
            for branch, action in legacy_branch_actions.items():
                if action == "delete":
                    _github_request_json(
                        "DELETE",
                        f"{repo_prefix}/branches/{urllib.parse.quote(branch)}/protection",
                        token=token,
                        timeout=timeout,
                        allow_404=True,
                    )

        # Post-apply read-only parity verification so maintainers confirm zero drift immediately.
        post_live_rulesets = drift.fetch_live_rulesets(
            repo=repo, token=token, api_base=base, timeout=timeout
        )
        post_legacy_protections: dict[str, dict[str, Any] | None] | None = None
        if remove_legacy_protection:
            post_legacy_protections = {
                branch: drift.fetch_legacy_branch_protection(
                    repo=repo,
                    token=token,
                    branch=branch,
                    api_base=base,
                    timeout=timeout,
                )
                for branch in resolved_legacy_branches
            }
        post_apply_audit = drift.audit_rulesets(
            post_live_rulesets,
            payload,
            legacy_branch_protections=post_legacy_protections,
        )

    return ApplyPlan(
        ruleset_action=ruleset_action,
        existing_ruleset_id=existing_id,
        drifts=drifts,
        diff_text=diff_text,
        legacy_protection_present=legacy_present,
        legacy_action=legacy_action,
        applied=apply,
        legacy_branch_actions=legacy_branch_actions,
        post_apply_audit=post_apply_audit,
    )


def _print_plan(plan: ApplyPlan, repo: str, spec_path: Path) -> None:
    mode = "APPLY" if plan.applied else "DRY-RUN"
    print(f"Ruleset Apply ({mode})")
    print(f"- Repository: {repo}")
    print(f"- Spec: {spec_path.as_posix()}")
    if plan.ruleset_action == "create":
        verb = "Created" if plan.applied else "Would create (POST)"
        print(f"- Ruleset: {verb} live branch ruleset from spec")
    elif plan.ruleset_action == "update":
        verb = "Updated" if plan.applied else "Would update (PUT)"
        print(
            f"- Ruleset: {verb} existing ruleset id={plan.existing_ruleset_id} "
            f"({len(plan.drifts)} drift(s) detected)"
        )
        for item in plan.drifts:
            print(f"  * {item}")
    else:
        print(
            f"- Ruleset: NO-OP (existing ruleset id={plan.existing_ruleset_id} "
            "already matches spec)"
        )

    if plan.diff_text:
        print("\n--- Preview Diff ---")
        print(plan.diff_text, end="")

    for branch, action in plan.legacy_branch_actions.items():
        if action == "delete":
            verb = "Deleted" if plan.applied else "Would delete (DELETE)"
            print(
                f"- Legacy protection ({branch}): {verb} branches/{branch}/protection"
            )
        elif action == "absent":
            print(
                f"- Legacy protection ({branch}): NO-OP "
                f"(branches/{branch}/protection already absent)"
            )

    if plan.post_apply_audit is not None:
        status = "PASS" if plan.post_apply_audit.passed else "FAIL"
        print(f"- Post-apply verification: {status}")
        if plan.post_apply_audit.matched_ruleset_name is not None:
            print(
                f"  * Matched ruleset: {plan.post_apply_audit.matched_ruleset_name} "
                f"(id={plan.post_apply_audit.matched_ruleset_id})"
            )
        for item in plan.post_apply_audit.drifts:
            print(f"  * Drift: {item}")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Idempotently preview (default dry-run) or apply a GitHub repository "
            "ruleset specification and optionally remove legacy branch protection."
        )
    )
    parser.add_argument(
        "--spec",
        type=Path,
        default=DEFAULT_SPEC_PATH,
        help="Path to committed ruleset JSON specification.",
    )
    parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY", ""),
        help="GitHub repository in 'owner/repo' format.",
    )
    parser.add_argument(
        "--token-env",
        default="GITHUB_TOKEN",
        help=(
            "Environment variable holding a short-lived admin GitHub token "
            "(default: GITHUB_TOKEN). Never store write tokens as CI secrets."
        ),
    )
    parser.add_argument(
        "--api-base",
        default=DEFAULT_API_BASE,
        help="GitHub REST API base URL (must be https://api.github.com).",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Execute write API requests (POST/PUT/DELETE). Without this flag, runs in dry-run mode.",
    )
    parser.add_argument(
        "--remove-legacy-protection",
        action="store_true",
        help=(
            "Check and remove legacy branches/<legacy-branch>/protection "
            "(previewed in dry-run; deleted only when --apply is also passed)."
        ),
    )
    parser.add_argument(
        "--legacy-branch",
        action="append",
        default=None,
        help=(
            "Branch checked for --remove-legacy-protection. Repeatable "
            "(default: all explicit refs/heads/* branches in --spec)."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        spec = json.loads(args.spec.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: Failed to read ruleset spec {args.spec}: {exc}", file=sys.stderr)
        return 1

    if not isinstance(spec, dict):
        print("ERROR: Ruleset spec must be a JSON object.", file=sys.stderr)
        return 1

    token = os.environ.get(args.token_env, "").strip()
    if not token:
        print(
            f"ERROR: Environment variable {args.token_env!r} is empty. "
            "Provide a short-lived interactive GitHub token with Administration permissions.",
            file=sys.stderr,
        )
        return 1

    if not args.repo:
        print(
            "ERROR: Pass --repo owner/repo or set GITHUB_REPOSITORY.",
            file=sys.stderr,
        )
        return 1

    try:
        plan = apply_ruleset(
            repo=args.repo,
            spec=spec,
            token=token,
            apply=args.apply,
            remove_legacy_protection=args.remove_legacy_protection,
            legacy_branches=args.legacy_branch,
            api_base=args.api_base,
        )
    except (ValueError, RuntimeError) as exc:
        print(f"ERROR: Ruleset apply failed: {exc}", file=sys.stderr)
        return 1

    _print_plan(plan, repo=args.repo, spec_path=args.spec)
    if plan.post_apply_audit is not None and not plan.post_apply_audit.passed:
        print(
            "ERROR: Post-apply ruleset verification failed: "
            f"{'; '.join(plan.post_apply_audit.drifts)}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
