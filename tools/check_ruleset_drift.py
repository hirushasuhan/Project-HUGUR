#!/usr/bin/env python3
"""Read-only GitHub Repository Ruleset Drift Auditor for Project-HUGUR.

Compares live GitHub repository rulesets against the committed specification in
`.github/rulesets/master-ci-gate.json` and exits non-zero (fail-closed) on any
governance drift, missing required status check, unexpected bypass actor, or
API/authentication error.

This tool is strictly read-only: it only issues HTTPS GET requests to the
GitHub REST API and never creates, updates, or deletes live rulesets.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SPEC_PATH = REPO_ROOT / ".github" / "rulesets" / "master-ci-gate.json"
DEFAULT_API_BASE = "https://api.github.com"
ALLOWED_API_HOSTS = frozenset({"api.github.com"})


class GitHubAPIError(RuntimeError):
    """Raised when the GitHub REST API returns a non-success HTTP status."""

    def __init__(
        self, method: str, path: str, status_code: int, detail: str = ""
    ) -> None:
        self.method = method
        self.path = path
        self.status_code = status_code
        self.detail = detail
        super().__init__(
            f"GitHub API {method} {path} failed with HTTP {status_code}: {detail}"
        )


@dataclasses.dataclass(frozen=True)
class DriftAuditResult:
    passed: bool
    matched_ruleset_name: str | None
    matched_ruleset_id: Any
    drifts: tuple[str, ...]
    warnings: tuple[str, ...] = ()


def _validate_api_base(api_base: str) -> str:
    """Require an HTTPS GitHub API base URL (fail-closed on non-HTTPS or untrusted host)."""
    parsed = urllib.parse.urlparse(api_base.strip())
    if parsed.scheme != "https":
        raise ValueError(f"API base URL must use https:// (got {api_base!r})")
    if parsed.hostname not in ALLOWED_API_HOSTS:
        raise ValueError(
            f"API base host {parsed.hostname!r} is not in allowed hosts {sorted(ALLOWED_API_HOSTS)}"
        )
    if parsed.username or parsed.password:
        raise ValueError("API base URL must not embed credentials")
    return api_base.rstrip("/")


def _parse_repo(repo: str) -> tuple[str, str]:
    """Validate and split a GitHub repository identifier in 'owner/repo' format."""
    parts = [p for p in repo.strip().split("/") if p]
    if len(parts) != 2:
        raise ValueError(f"Repository must be in 'owner/repo' format (got {repo!r})")
    return parts[0], parts[1]


def _validate_request_url(url: str) -> urllib.parse.ParseResult:
    """Require an HTTPS GitHub API URL on an allowed host without embedded credentials."""
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme != "https":
        raise ValueError(f"Refusing non-HTTPS or untrusted request URL: {url!r}")
    if parsed.hostname not in ALLOWED_API_HOSTS:
        raise ValueError(f"Refusing non-HTTPS or untrusted request URL: {url!r}")
    if parsed.username or parsed.password:
        raise ValueError(f"Refusing request URL with embedded credentials: {url!r}")
    return parsed


def _parse_next_link(link_header: str | None) -> str | None:
    """Extract the `rel=\"next\"` URL from a GitHub HTTP Link header, if present."""
    if not link_header or not isinstance(link_header, str):
        return None
    for part in link_header.split(","):
        segments = [seg.strip() for seg in part.split(";")]
        if not segments:
            continue
        url_part = segments[0]
        if not (url_part.startswith("<") and url_part.endswith(">")):
            continue
        for param in segments[1:]:
            key, sep, val = param.partition("=")
            if sep and key.strip().lower() == "rel":
                rel_value = val.strip().strip('"').strip("'").lower()
                if rel_value == "next":
                    return url_part[1:-1].strip()
    return None


def _github_request_json_with_headers(
    method: str,
    url: str,
    token: str,
    payload: dict[str, Any] | None = None,
    timeout: int = 20,
    allow_404: bool = False,
    allow_empty_body: bool = False,
    user_agent: str = "Project-HUGUR-Ruleset-Drift-Audit",
) -> tuple[int, Any, str | None]:
    """Perform an HTTPS GitHub REST API request and return (status, json_data, link_header)."""
    parsed = _validate_request_url(url)

    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": user_agent,
    }
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            status = getattr(resp, "status", 200)
            raw = resp.read().decode("utf-8")
            resp_headers = getattr(resp, "headers", None)
            raw_link = (
                resp_headers.get("Link")
                if resp_headers is not None and hasattr(resp_headers, "get")
                else None
            )
            link_header = raw_link if isinstance(raw_link, str) else None
    except urllib.error.HTTPError as exc:
        if allow_404 and exc.code == 404:
            return 404, None, None
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            detail = ""
        raise GitHubAPIError(
            method=method,
            path=parsed.path,
            status_code=exc.code,
            detail=detail,
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"GitHub API {method} {parsed.path} network error: {exc.reason}"
        ) from exc

    if allow_empty_body and not raw.strip():
        return status, None, link_header
    try:
        return status, json.loads(raw), link_header
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"GitHub API {method} {parsed.path} returned malformed JSON: {exc}"
        ) from exc


def _github_request_json(
    method: str,
    url: str,
    token: str,
    payload: dict[str, Any] | None = None,
    timeout: int = 20,
    allow_404: bool = False,
    allow_empty_body: bool = False,
    user_agent: str = "Project-HUGUR-Ruleset-Drift-Audit",
) -> tuple[int, Any]:
    """Perform an HTTPS GitHub REST API request with strict host/scheme validation."""
    status, data, _ = _github_request_json_with_headers(
        method,
        url,
        token=token,
        payload=payload,
        timeout=timeout,
        allow_404=allow_404,
        allow_empty_body=allow_empty_body,
        user_agent=user_agent,
    )
    return status, data


def _github_get_json_with_headers(
    url: str, token: str, timeout: int = 20
) -> tuple[Any, str | None]:
    """Perform a strictly read-only HTTPS GET request and return (json_data, link_header)."""
    _, data, link_header = _github_request_json_with_headers(
        "GET",
        url,
        token=token,
        timeout=timeout,
        allow_empty_body=False,
    )
    return data, link_header


def _github_get_json(url: str, token: str, timeout: int = 20) -> Any:
    """Perform a strictly read-only HTTPS GET request to the GitHub REST API."""
    data, _ = _github_get_json_with_headers(url, token=token, timeout=timeout)
    return data


def fetch_live_rulesets(
    repo: str,
    token: str,
    api_base: str = DEFAULT_API_BASE,
    timeout: int = 20,
) -> list[dict[str, Any]]:
    """Fetch full branch ruleset definitions from GitHub (read-only, paginated)."""
    owner, name = _parse_repo(repo)
    base = _validate_api_base(api_base)

    next_url: str | None = (
        f"{base}/repos/{urllib.parse.quote(owner)}/{urllib.parse.quote(name)}"
        "/rulesets?includes_parents=false&per_page=100"
    )
    summaries: list[Any] = []
    seen_urls: set[str] = set()
    while next_url is not None:
        _validate_request_url(next_url)
        if next_url in seen_urls:
            raise RuntimeError(
                f"GitHub API pagination loop detected for URL: {next_url!r}"
            )
        seen_urls.add(next_url)
        page_summaries, link_header = _github_get_json_with_headers(
            next_url, token=token, timeout=timeout
        )
        if not isinstance(page_summaries, list):
            raise RuntimeError(
                f"Expected list from /rulesets endpoint, got {type(page_summaries).__name__}"
            )
        summaries.extend(page_summaries)
        next_url = _parse_next_link(link_header)

    full_rulesets: list[dict[str, Any]] = []
    for item in summaries:
        if not isinstance(item, dict):
            continue
        if item.get("target") != "branch":
            continue
        ruleset_id = item.get("id")
        if ruleset_id is None:
            full_rulesets.append(item)
            continue
        detail_url = (
            f"{base}/repos/{urllib.parse.quote(owner)}/{urllib.parse.quote(name)}"
            f"/rulesets/{urllib.parse.quote(str(ruleset_id))}"
        )
        detail = _github_get_json(detail_url, token=token, timeout=timeout)
        if isinstance(detail, dict):
            full_rulesets.append(detail)
    return full_rulesets


def fetch_legacy_branch_protection(
    repo: str,
    token: str,
    branch: str = "master",
    api_base: str = DEFAULT_API_BASE,
    timeout: int = 20,
) -> dict[str, Any] | None:
    """Check whether legacy branch protection exists on `branch` (strictly read-only).

    Returns ``None`` when GitHub responds HTTP 404 (no legacy protection active),
    returns the parsed JSON dict when legacy protection is active (HTTP 200),
    and raises ``RuntimeError`` on any other HTTP, network, or JSON error.
    """
    owner, name = _parse_repo(repo)
    base = _validate_api_base(api_base)
    url = (
        f"{base}/repos/{urllib.parse.quote(owner)}/{urllib.parse.quote(name)}"
        f"/branches/{urllib.parse.quote(branch)}/protection"
    )
    status, data = _github_request_json(
        "GET",
        url,
        token=token,
        timeout=timeout,
        allow_404=True,
        allow_empty_body=False,
    )
    if status == 404:
        return None
    if not isinstance(data, dict):
        parsed = urllib.parse.urlparse(url)
        raise RuntimeError(
            f"Expected object from {parsed.path}, got {type(data).__name__}"
        )
    return data


def _extract_rules_by_type(ruleset: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rules = ruleset.get("rules")
    if not isinstance(rules, list):
        return {}
    by_type: dict[str, dict[str, Any]] = {}
    for rule in rules:
        if isinstance(rule, dict) and isinstance(rule.get("type"), str):
            by_type[rule["type"]] = rule
    return by_type


def compare_ruleset_against_spec(
    live: dict[str, Any],
    spec: dict[str, Any],
    *,
    allow_omitted_bypass_actors: bool = False,
    warnings: list[str] | None = None,
) -> list[str]:
    """Return a list of drift descriptions comparing one live ruleset to spec."""
    drifts: list[str] = []

    expected_target = spec.get("target", "branch")
    if live.get("target") != expected_target:
        drifts.append(
            f"target mismatch: expected {expected_target!r}, got {live.get('target')!r}"
        )

    expected_enforcement = spec.get("enforcement", "active")
    if live.get("enforcement") != expected_enforcement:
        drifts.append(
            f"enforcement mismatch: expected {expected_enforcement!r}, "
            f"got {live.get('enforcement')!r}"
        )

    # Branch ref conditions
    spec_ref = spec.get("conditions", {}).get("ref_name", {})
    live_ref = live.get("conditions", {}).get("ref_name", {})
    if not isinstance(live_ref, dict):
        drifts.append("conditions.ref_name missing or malformed")
    else:
        spec_includes = set(spec_ref.get("include", []))
        live_includes = set(live_ref.get("include", []))
        # Every explicit branch ref in spec must be covered in live include list.
        missing_refs = sorted(spec_includes - live_includes)
        if missing_refs:
            drifts.append(f"missing ref_name.include entries: {missing_refs}")

        live_excludes = set(live_ref.get("exclude", []))
        conflicting_excludes = sorted(live_excludes & spec_includes)
        if conflicting_excludes:
            drifts.append(
                f"protected refs appear in ref_name.exclude: {conflicting_excludes}"
            )
        if spec_ref.get("exclude") == [] and live_excludes:
            drifts.append(
                f"ref_name.exclude expected empty [], got {sorted(live_excludes)}"
            )

    # Bypass actors
    expected_bypass = spec.get("bypass_actors", [])
    live_bypass = live.get("bypass_actors")
    if "bypass_actors" not in live or live_bypass is None:
        if allow_omitted_bypass_actors:
            msg = (
                "bypass_actors omitted from live ruleset payload (got None); "
                "GitHub strips bypass_actors for tokens without write access to the ruleset. "
                "Skipped because --allow-omitted-bypass-actors is enabled for read-only "
                "Administration: Read-only audits; verify bypass_actors periodically with an "
                "owner token."
            )
            if warnings is not None:
                warnings.append(msg)
        else:
            drifts.append(
                "bypass_actors omitted from live ruleset payload (got None): "
                "GitHub omits bypass_actors when the token lacks repository "
                "Administration: Read-only permission; verify the GitHub App "
                "installation permissions."
            )
    elif not isinstance(live_bypass, list):
        drifts.append(
            f"bypass_actors non-list payload: expected list, got {type(live_bypass).__name__}"
        )
    elif expected_bypass == [] and len(live_bypass) > 0:
        drifts.append(
            f"bypass_actors must be empty [], found {len(live_bypass)} actor(s): {live_bypass}"
        )
    elif live_bypass != expected_bypass:
        drifts.append(
            f"bypass_actors mismatch: expected {expected_bypass}, got {live_bypass}"
        )

    # Rules
    spec_rules = _extract_rules_by_type(spec)
    live_rules = _extract_rules_by_type(live)

    for rule_type in spec_rules:
        if rule_type not in live_rules:
            drifts.append(f"missing required rule: {rule_type!r}")

    if "pull_request" in spec_rules and "pull_request" in live_rules:
        spec_pr = spec_rules["pull_request"].get("parameters", {})
        live_pr = live_rules["pull_request"].get("parameters", {})
        if not isinstance(live_pr, dict):
            drifts.append("pull_request.parameters missing or malformed")
        else:
            for bool_field in (
                "require_code_owner_review",
                "dismiss_stale_reviews_on_push",
                "require_last_push_approval",
                "required_review_thread_resolution",
            ):
                if (
                    bool_field in spec_pr
                    and live_pr.get(bool_field) is not spec_pr[bool_field]
                ):
                    drifts.append(
                        f"pull_request.{bool_field} mismatch: "
                        f"expected {spec_pr[bool_field]!r}, got {live_pr.get(bool_field)!r}"
                    )
            min_reviews = spec_pr.get("required_approving_review_count", 0)
            actual_reviews = live_pr.get("required_approving_review_count")
            if not isinstance(actual_reviews, int) or isinstance(actual_reviews, bool):
                drifts.append(
                    f"pull_request.required_approving_review_count invalid: {actual_reviews!r}"
                )
            elif actual_reviews < min_reviews:
                drifts.append(
                    f"pull_request.required_approving_review_count too low: "
                    f"expected >= {min_reviews}, got {actual_reviews}"
                )

    if (
        "required_status_checks" in spec_rules
        and "required_status_checks" in live_rules
    ):
        spec_sc = spec_rules["required_status_checks"].get("parameters", {})
        live_sc = live_rules["required_status_checks"].get("parameters", {})
        if not isinstance(live_sc, dict):
            drifts.append("required_status_checks.parameters missing or malformed")
        else:
            if live_sc.get("strict_required_status_checks_policy") is not spec_sc.get(
                "strict_required_status_checks_policy"
            ):
                drifts.append(
                    "required_status_checks.strict_required_status_checks_policy mismatch: "
                    f"expected {spec_sc.get('strict_required_status_checks_policy')!r}, "
                    f"got {live_sc.get('strict_required_status_checks_policy')!r}"
                )
            if "do_not_enforce_on_create" in spec_sc and live_sc.get(
                "do_not_enforce_on_create"
            ) is not spec_sc.get("do_not_enforce_on_create"):
                drifts.append(
                    "required_status_checks.do_not_enforce_on_create mismatch: "
                    f"expected {spec_sc.get('do_not_enforce_on_create')!r}, "
                    f"got {live_sc.get('do_not_enforce_on_create')!r}"
                )
            spec_contexts = {
                c["context"]
                for c in spec_sc.get("required_status_checks", [])
                if isinstance(c, dict) and isinstance(c.get("context"), str)
            }
            live_checks = live_sc.get("required_status_checks", [])
            live_contexts = (
                {
                    c["context"]
                    for c in live_checks
                    if isinstance(c, dict) and isinstance(c.get("context"), str)
                }
                if isinstance(live_checks, list)
                else set()
            )
            missing_contexts = sorted(spec_contexts - live_contexts)
            if missing_contexts:
                drifts.append(
                    f"missing required status check context(s): {missing_contexts} "
                    f"(live contexts: {sorted(live_contexts)})"
                )
            stale_contexts = sorted(live_contexts - spec_contexts)
            if stale_contexts:
                drifts.append(
                    f"unexpected/stale required status check context(s): {stale_contexts} "
                    f"(spec contexts: {sorted(spec_contexts)})"
                )

    return drifts


def extract_spec_legacy_branches(spec: dict[str, Any]) -> list[str]:
    """Derive explicit branch names from spec `conditions.ref_name.include`.

    Ignores symbolic patterns (e.g. `~DEFAULT_BRANCH`) and glob wildcards
    (`*`, `?`, `[`, `]`). Falls back to `["master"]` if no explicit branch
    refs are declared.
    """
    conditions = spec.get("conditions")
    ref_name = conditions.get("ref_name") if isinstance(conditions, dict) else None
    includes = ref_name.get("include") if isinstance(ref_name, dict) else None

    branches: list[str] = []
    if isinstance(includes, list):
        for entry in includes:
            if not isinstance(entry, str) or not entry.startswith("refs/heads/"):
                continue
            branch = entry.removeprefix("refs/heads/").strip()
            if not branch or branch.startswith("~"):
                continue
            if any(ch in branch for ch in "*?[]"):
                continue
            if branch not in branches:
                branches.append(branch)
    return branches or ["master"]


def _resolve_legacy_branches(
    cli_branches: Sequence[str] | None, spec: dict[str, Any]
) -> list[str]:
    """Resolve the list of branches to audit for legacy branch protection."""
    if not cli_branches:
        return extract_spec_legacy_branches(spec)
    resolved: list[str] = []
    for raw in cli_branches:
        for part in raw.split(","):
            branch = part.strip()
            if branch and branch not in resolved:
                resolved.append(branch)
    if not resolved:
        raise ValueError("--legacy-branch must specify at least one non-empty branch")
    return resolved


def audit_rulesets(
    live_rulesets: Sequence[dict[str, Any]],
    spec: dict[str, Any],
    *,
    legacy_branch_protection: dict[str, Any] | None = None,
    legacy_branch_name: str = "master",
    legacy_branch_protections: Mapping[str, dict[str, Any] | None] | None = None,
    allow_omitted_bypass_actors: bool = False,
) -> DriftAuditResult:
    """Audit a collection of live rulesets against the committed specification."""
    extra_drifts: list[str] = []
    audited_legacy: dict[str, dict[str, Any] | None] = {}
    if legacy_branch_protections is not None:
        audited_legacy.update(legacy_branch_protections)
    if legacy_branch_protection is not None and (
        legacy_branch_name not in audited_legacy
        or audited_legacy[legacy_branch_name] is None
    ):
        audited_legacy[legacy_branch_name] = legacy_branch_protection

    for branch, protection in audited_legacy.items():
        if protection is not None:
            extra_drifts.append(
                f"Legacy branch protection is still active on branches/{branch}/protection "
                f"(remove it so only the repository ruleset governs {branch})."
            )

    branch_rulesets = [
        r for r in live_rulesets if isinstance(r, dict) and r.get("target") == "branch"
    ]
    if not branch_rulesets:
        return DriftAuditResult(
            passed=False,
            matched_ruleset_name=None,
            matched_ruleset_id=None,
            drifts=(
                "No branch rulesets found in live GitHub repository settings "
                f"(expected active ruleset matching {spec.get('name')!r}).",
                *extra_drifts,
            ),
        )

    best_candidate: dict[str, Any] | None = None
    best_drifts: list[str] | None = None
    best_warnings: list[str] = []

    for candidate in branch_rulesets:
        candidate_warnings: list[str] = []
        drifts = compare_ruleset_against_spec(
            candidate,
            spec,
            allow_omitted_bypass_actors=allow_omitted_bypass_actors,
            warnings=candidate_warnings,
        )
        if not drifts:
            if extra_drifts:
                return DriftAuditResult(
                    passed=False,
                    matched_ruleset_name=str(candidate.get("name", "")),
                    matched_ruleset_id=candidate.get("id"),
                    drifts=tuple(extra_drifts),
                    warnings=tuple(candidate_warnings),
                )
            return DriftAuditResult(
                passed=True,
                matched_ruleset_name=str(candidate.get("name", "")),
                matched_ruleset_id=candidate.get("id"),
                drifts=(),
                warnings=tuple(candidate_warnings),
            )
        if best_drifts is None or len(drifts) < len(best_drifts):
            best_candidate = candidate
            best_drifts = drifts
            best_warnings = candidate_warnings

    assert best_candidate is not None and best_drifts is not None
    return DriftAuditResult(
        passed=False,
        matched_ruleset_name=str(best_candidate.get("name", "")),
        matched_ruleset_id=best_candidate.get("id"),
        drifts=tuple(best_drifts + extra_drifts),
        warnings=tuple(best_warnings),
    )


def _write_summary(
    result: DriftAuditResult, spec_path: Path, source_label: str
) -> None:
    lines = [
        "## Ruleset Drift Audit",
        "",
        f"- **Spec:** `{spec_path.as_posix()}`",
        f"- **Source:** `{source_label}`",
        f"- **Status:** {'PASS' if result.passed else 'FAIL'}",
    ]
    if result.matched_ruleset_name is not None:
        lines.append(
            f"- **Evaluated Ruleset:** `{result.matched_ruleset_name}` "
            f"(id=`{result.matched_ruleset_id}`)"
        )
    if result.drifts:
        lines.append("")
        lines.append("### Detected Drift")
        for item in result.drifts:
            lines.append(f"- {item}")
    if result.warnings:
        lines.append("")
        lines.append("### Warnings")
        for item in result.warnings:
            lines.append(f"- {item}")

    text = "\n".join(lines) + "\n"
    print(text, end="")
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(text)


def _format_api_error_diagnostic(exc: Exception, token_env: str) -> tuple[str, str]:
    """Build an actionable (title, message) pair for GitHub API failures."""
    status_code = exc.status_code if isinstance(exc, GitHubAPIError) else None
    if status_code is None:
        exc_text = str(exc)
        if "HTTP 401" in exc_text:
            status_code = 401
        elif "HTTP 403" in exc_text:
            status_code = 403

    if status_code == 401:
        return (
            "ruleset-drift-audit auth error (HTTP 401)",
            f"{exc}. Authentication failed for token in {token_env!r}: the token may be "
            "expired, revoked, or malformed. In GitHub Actions, verify vars.RULESET_AUDIT_APP_ID "
            "and secrets.RULESET_AUDIT_APP_PRIVATE_KEY for the read-only GitHub App, or mint "
            "a fresh read-only token for local audits.",
        )
    if status_code == 403:
        return (
            "ruleset-drift-audit permission error (HTTP 403)",
            f"{exc}. Access denied for token in {token_env!r}: confirm the read-only GitHub App "
            "is installed on the target repository with Administration: Read-only permission "
            "(never grant write permissions).",
        )
    return ("ruleset-drift-audit API error", str(exc))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only audit comparing live GitHub rulesets against a committed ruleset JSON spec."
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
        help="GitHub repository in 'owner/repo' format (used when querying live API).",
    )
    parser.add_argument(
        "--token-env",
        default="RULESET_AUDIT_TOKEN",
        help="Environment variable holding a read-only GitHub token with Administration: read.",
    )
    parser.add_argument(
        "--api-base",
        default=DEFAULT_API_BASE,
        help="GitHub REST API base URL (must be https://api.github.com).",
    )
    parser.add_argument(
        "--live-rulesets-file",
        type=Path,
        default=None,
        help="Optional local JSON file of live rulesets (list or single object) for offline simulation/testing.",
    )
    parser.add_argument(
        "--legacy-protection-file",
        type=Path,
        default=None,
        help="Optional local JSON file simulating branches/<legacy-branch>/protection (object or null) for offline testing.",
    )
    parser.add_argument(
        "--legacy-branch",
        action="append",
        default=None,
        help=(
            "Branch checked for absence of legacy branch protection. Repeatable "
            "(default: all explicit refs/heads/* branches in --spec)."
        ),
    )
    parser.add_argument(
        "--allow-omitted-bypass-actors",
        action="store_true",
        default=False,
        help=(
            "Emit a warning instead of failing when GitHub omits bypass_actors (None) "
            "from the live ruleset payload under read-only Administration: Read-only "
            "tokens. Still fails closed on mismatched or non-list bypass_actors payloads."
        ),
    )
    args = parser.parse_args(argv)

    try:
        spec = json.loads(args.spec.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"::error title=ruleset-drift-audit spec error::{exc}", file=sys.stderr)
        return 1

    if not isinstance(spec, dict):
        print(
            "::error title=ruleset-drift-audit spec error::Ruleset spec must be a JSON object.",
            file=sys.stderr,
        )
        return 1

    try:
        legacy_branches = _resolve_legacy_branches(args.legacy_branch, spec)
    except ValueError as exc:
        print(
            f"::error title=ruleset-drift-audit argument error::{exc}", file=sys.stderr
        )
        return 1

    legacy_protection: dict[str, Any] | None = None
    legacy_protections: dict[str, dict[str, Any] | None] | None = None
    if args.live_rulesets_file is not None:
        try:
            raw_live = json.loads(args.live_rulesets_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(
                f"::error title=ruleset-drift-audit live file error::{exc}",
                file=sys.stderr,
            )
            return 1
        if isinstance(raw_live, dict):
            live_rulesets: list[dict[str, Any]] = [raw_live]
        elif isinstance(raw_live, list):
            live_rulesets = [r for r in raw_live if isinstance(r, dict)]
        else:
            print(
                "::error title=ruleset-drift-audit live file error::Live rulesets JSON must be a list or object.",
                file=sys.stderr,
            )
            return 1
        if args.legacy_protection_file is not None:
            try:
                raw_legacy = json.loads(
                    args.legacy_protection_file.read_text(encoding="utf-8")
                )
            except (OSError, json.JSONDecodeError) as exc:
                print(
                    f"::error title=ruleset-drift-audit legacy file error::{exc}",
                    file=sys.stderr,
                )
                return 1
            if raw_legacy is None:
                legacy_protection = None
            elif isinstance(raw_legacy, dict):
                legacy_protection = raw_legacy
            else:
                print(
                    "::error title=ruleset-drift-audit legacy file error::Legacy protection JSON must be an object or null.",
                    file=sys.stderr,
                )
                return 1
        source_label = f"file:{args.live_rulesets_file.as_posix()}"
    else:
        token = os.environ.get(args.token_env, "").strip()
        if not token:
            print(
                f"::error title=ruleset-drift-audit missing token::Environment variable "
                f"{args.token_env!r} is empty. In GitHub Actions, configure repository variable "
                "vars.RULESET_AUDIT_APP_ID and secret secrets.RULESET_AUDIT_APP_PRIVATE_KEY "
                "for the read-only GitHub App (Administration: Read-only), or export a "
                f"read-only token in {args.token_env} for local audits.",
                file=sys.stderr,
            )
            return 1
        if not args.repo:
            print(
                "::error title=ruleset-drift-audit missing repo::Pass --repo owner/repo or set GITHUB_REPOSITORY.",
                file=sys.stderr,
            )
            return 1
        try:
            live_rulesets = fetch_live_rulesets(
                repo=args.repo, token=token, api_base=args.api_base
            )
            legacy_protections = {
                branch: fetch_legacy_branch_protection(
                    repo=args.repo,
                    token=token,
                    branch=branch,
                    api_base=args.api_base,
                )
                for branch in legacy_branches
            }
        except (ValueError, RuntimeError) as exc:
            error_title, error_message = _format_api_error_diagnostic(
                exc, args.token_env
            )
            print(
                f"::error title={error_title}::{error_message}",
                file=sys.stderr,
            )
            return 1
        source_label = f"github:{args.repo}"

    result = audit_rulesets(
        live_rulesets,
        spec,
        legacy_branch_protection=legacy_protection,
        legacy_branch_name=legacy_branches[0],
        legacy_branch_protections=legacy_protections,
        allow_omitted_bypass_actors=args.allow_omitted_bypass_actors,
    )
    _write_summary(result, args.spec, source_label)
    for item in result.warnings:
        print(
            f"::warning title=ruleset-drift-audit warning::{item}",
            file=sys.stderr,
        )
    if not result.passed:
        print(
            "::error title=ruleset-drift-audit failed::Live GitHub rulesets drifted from "
            f"{args.spec.as_posix()}: {'; '.join(result.drifts)}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
