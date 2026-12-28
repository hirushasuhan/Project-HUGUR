#!/usr/bin/env python3
"""Fail-closed CODEOWNERS Security-Boundary Parity Gate for HUGUR AI (PAI).

Parses `.github/CODEOWNERS` using GitHub CODEOWNERS / gitignore-style
last-match-wins semantics and verifies that:
  1. Every tracked file in the 7 core security-boundary domains has an
     effective owner (`@hirushasuhan`).
  2. Every tracked file matched by `TRIGGER_RULES` in
     `tools/check_threat_model_sync.py` has an effective owner (`@hirushasuhan`).
  3. All required trust-root and merge-gate governance files have effective
     ownership.
  4. Every non-comment rule in `.github/CODEOWNERS` matches at least one
     tracked file (rejects stale or nonexistent paths such as
     `desktop/src-tauri/capabilities/`).

Uses Python 3.12 standard library modules and existing repository modules only.
Exits 0 on full parity and 1 on any coverage gap, dead rule, or error.
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = Path(__file__).resolve().parent
for _p in (str(REPO_ROOT), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import check_threat_model_sync  # noqa: E402

REQUIRED_OWNER = "@hirushasuhan"
DEFAULT_CODEOWNERS_REL = ".github/CODEOWNERS"

# Verified core security-boundary files across all 7 architectural domains.
CORE_SECURITY_BOUNDARY_DOMAINS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    (
        "Win32 and Linux sandboxing",
        (
            "research/sandbox.py",
            "research/sandbox_win32.py",
            "research/sandbox_linux.py",
            "research/sandbox_policy.py",
            "research/subprocess_win32.py",
            "research/ast_guard.py",
            "research/ast_chassis_verifier.py",
            "research/safe_code_runner.py",
            "research/verify_loop.py",
            "research/eval_harness.py",
            "core/src/verify_loop.rs",
            "core/src/win32.rs",
        ),
    ),
    (
        "Ed25519 verification and updater",
        (
            "research/ed25519_ref.py",
            "research/updater.py",
            "research/apply_pending_update.py",
            "research/sign_release.py",
            "research/trust.json",
            "desktop/apply_pending_update.py",
            "core/src/ed25519.rs",
            "core/src/updater.rs",
            "core/src/bin/pai_launcher.rs",
            "tools/sign_catalog.py",
            "tools/verify_release_archive.py",
            "tools/package_release.py",
        ),
    ),
    (
        "Air-gap isolation",
        (
            "research/net_guard.py",
            "research/outbound_policy.py",
            "research/raw_http.py",
            "research/internet_service.py",
            "research/network_pipeline.py",
            "research/cloud_ai.py",
            "research/data_verifier.py",
            "research/ingest.py",
            "core/src/url_policy.rs",
            "core/src/ingest.rs",
        ),
    ),
    (
        "GGUF KV-cache memory sizing",
        (
            "research/model_resource_manager.py",
            "research/memory_optimizer.py",
            "research/memory_probe.py",
            "research/model_family_spec.py",
            "research/model_profiles.json",
            "research/service_manager.py",
            "research/local_sidecars.py",
            "research/sidecar_installer.py",
            "research/hardware_telemetry.py",
            "research/hardware_deep_probe.py",
        ),
    ),
    (
        "Rust policy core and pai_core_ext",
        (
            "core/Cargo.toml",
            "core/Cargo.lock",
            "core/build.rs",
            "core/src/lib.rs",
            "core/src/cli.rs",
            "core/src/bridge.rs",
            "core/src/tier.rs",
            "core/src/conformance.rs",
            "core/src/bin/hugur-core.rs",
            "core/src/bin/pai-core.rs",
            "core/pai_core_ext/Cargo.toml",
            "core/pai_core_ext/src/lib.rs",
            "research/pai_core_bridge.py",
            "research/pai_core_ext.py",
            "research/conformance.py",
        ),
    ),
    (
        "Tauri desktop shell and bridge server",
        (
            "desktop/bridge_server.py",
            "desktop/desktop_launcher.py",
            "desktop/src-tauri/tauri.conf.json",
            "desktop/src-tauri/gen/schemas/capabilities.json",
            "desktop/src-tauri/src/main.rs",
            "desktop/src-tauri/src/release_slots.rs",
            "desktop/src-tauri/Cargo.toml",
            "desktop/src-tauri/build.rs",
            "desktop/scripts/validate_tauri_config.py",
        ),
    ),
    (
        "Threat-model docs and merge-gate governance",
        (
            "docs/CONSTITUTION.md",
            "docs/TRUST_BOUNDARY_DIAGRAM.md",
            "docs/STRIDE_THREAT_MODEL.md",
            "docs/THREAT_MODEL.md",
            ".github/CODEOWNERS",
            ".github/workflows/windows-ci.yml",
            ".github/rulesets/master-ci-gate.json",
            "tools/check_trust_root.py",
            "tools/check_threat_model_sync.py",
            "tools/check_codeowners_parity.py",
            "tools/check_unsafe_isolation.py",
            "tools/check_secrets.py",
            "tools/ci_gate_runner.py",
            "tools/detect_desktop_ci_changes.py",
            "tools/check_ruleset_drift.py",
            "tools/apply_ruleset.py",
            "tools/check_subprocess_win32.py",
            "tools/check_release_version.py",
            "tools/playwright_test_helper.py",
            "tools/windows_parity_run.py",
        ),
    ),
)

# Non-tracked files that must still be explicitly protected if present.
REQUIRED_GOVERNANCE_PATHS: Tuple[str, ...] = (
    "docs/CONSTITUTION.md",
    "research/trust.json",
    ".github/CODEOWNERS",
    ".github/rulesets/master-ci-gate.json",
    "tools/check_trust_root.py",
    "tools/check_threat_model_sync.py",
    "tools/check_codeowners_parity.py",
)


@dataclasses.dataclass(frozen=True)
class CodeownersRule:
    line_number: int
    raw_pattern: str
    owners: Tuple[str, ...]
    regex: re.Pattern[str]

    def matches(self, repo_rel_path: str) -> bool:
        return bool(self.regex.match(repo_rel_path))


@dataclasses.dataclass(frozen=True)
class ParityReport:
    passed: bool
    core_total: int
    core_covered: int
    uncovered_core: Dict[str, List[str]]
    missing_core_files: Dict[str, List[str]]
    trigger_total: int
    trigger_covered: int
    uncovered_trigger: Dict[str, List[str]]
    uncovered_governance: List[str]
    dead_rules: List[Tuple[int, str]]
    errors: List[str]


def normalize_repo_path(raw_path: str) -> str:
    norm = raw_path.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def _glob_to_regex_fragment(pattern: str) -> str:
    """Translate a gitignore/CODEOWNERS glob fragment into a regex string."""
    out: List[str] = []
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                # Double-star wildcard
                if i + 2 < n and pattern[i + 2] == "/":
                    out.append("(?:.*/)?")
                    i += 3
                    continue
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
            i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(ch))
            i += 1
    return "".join(out)


def compile_codeowners_pattern(raw_pattern: str) -> re.Pattern[str]:
    """Compile a GitHub CODEOWNERS pattern into a full-path regex."""
    pattern = raw_pattern.strip()
    if not pattern:
        raise ValueError("CODEOWNERS pattern must be non-empty.")

    directory_only = pattern.endswith("/")
    stripped = pattern.rstrip("/")
    anchored = stripped.startswith("/") or ("/" in stripped)
    body = stripped.lstrip("/")

    body_re = _glob_to_regex_fragment(body)
    prefix = "^" if anchored else "^(?:.*/)?"

    if directory_only:
        full_re = f"{prefix}{body_re}/.+$"
    else:
        # In GitHub CODEOWNERS, a pattern without trailing slash matches both a
        # file at that path and any file underneath if it is a directory.
        full_re = f"{prefix}{body_re}(?:/.*)?$"

    return re.compile(full_re)


def _split_codeowners_line(line: str) -> List[str]:
    """Split a CODEOWNERS rule line into [pattern, owner1, ...], respecting escaped spaces."""
    tokens: List[str] = []
    buf: List[str] = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\" and i + 1 < n and line[i + 1] == " ":
            buf.append(" ")
            i += 2
            continue
        if ch == "#" and (not buf):
            # Start of inline comment
            break
        if ch.isspace():
            if buf:
                tokens.append("".join(buf))
                buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    if buf:
        tokens.append("".join(buf))
    return tokens


def parse_codeowners(text: str) -> List[CodeownersRule]:
    """Parse `.github/CODEOWNERS` content into ordered rules (last match wins)."""
    rules: List[CodeownersRule] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        tokens = _split_codeowners_line(stripped)
        if not tokens:
            continue
        pattern = tokens[0]
        owners = tuple(tokens[1:])
        regex = compile_codeowners_pattern(pattern)
        rules.append(
            CodeownersRule(
                line_number=line_no,
                raw_pattern=pattern,
                owners=owners,
                regex=regex,
            )
        )
    return rules


def resolve_owners(
    rules: Sequence[CodeownersRule], repo_rel_path: str
) -> Tuple[str, ...]:
    """Return effective owners for repo_rel_path using last-match-wins semantics."""
    norm = normalize_repo_path(repo_rel_path)
    effective: Tuple[str, ...] = ()
    for rule in rules:
        if rule.matches(norm):
            effective = rule.owners
    return effective


def list_tracked_files(repo_root: Path = REPO_ROOT) -> List[str]:
    """Return normalized tracked file paths from `git ls-files` (fails closed on error)."""
    proc = subprocess.run(
        ["git", "ls-files"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        detail = (
            proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        )
        raise RuntimeError(f"git ls-files failed (failing closed): {detail}")
    return [
        normalize_repo_path(line) for line in proc.stdout.splitlines() if line.strip()
    ]


def evaluate_parity(
    codeowners_text: str,
    tracked_files: Iterable[str],
    *,
    required_owner: str = REQUIRED_OWNER,
    core_domains: Sequence[Tuple[str, Sequence[str]]] = CORE_SECURITY_BOUNDARY_DOMAINS,
    required_governance_paths: Sequence[str] = REQUIRED_GOVERNANCE_PATHS,
    check_dead_rules: bool = True,
) -> ParityReport:
    """Evaluate CODEOWNERS coverage across core domains, TRIGGER_RULES, and governance."""
    rules = parse_codeowners(codeowners_text)
    tracked_list = sorted(
        {normalize_repo_path(f) for f in tracked_files if normalize_repo_path(f)}
    )
    tracked_set = set(tracked_list)
    errors: List[str] = []

    if not rules:
        errors.append("CODEOWNERS contains no ownership rules.")

    # 1. Core security-boundary domains
    seen_core: set[str] = set()
    core_covered_set: set[str] = set()
    uncovered_core: Dict[str, List[str]] = {}
    missing_core_files: Dict[str, List[str]] = {}

    for domain_name, domain_paths in core_domains:
        for raw_path in domain_paths:
            norm = normalize_repo_path(raw_path)
            seen_core.add(norm)
            if norm not in tracked_set:
                missing_core_files.setdefault(domain_name, []).append(norm)
                continue
            owners = resolve_owners(rules, norm)
            if required_owner in owners:
                core_covered_set.add(norm)
            else:
                uncovered_core.setdefault(domain_name, []).append(norm)

    if missing_core_files:
        for domain, paths in sorted(missing_core_files.items()):
            errors.append(
                f"Core boundary domain '{domain}' references untracked/missing file(s): "
                + ", ".join(sorted(paths))
            )

    if uncovered_core:
        for domain, paths in sorted(uncovered_core.items()):
            errors.append(
                f"Core boundary domain '{domain}' has file(s) without {required_owner}: "
                + ", ".join(sorted(paths))
            )

    # 2. All tracked files matched by TRIGGER_RULES in tools/check_threat_model_sync.py
    triggered_map = check_threat_model_sync.find_triggered_files(tracked_list)
    trigger_total = len(triggered_map)
    trigger_covered = 0
    uncovered_trigger: Dict[str, List[str]] = {}

    for path, categories in sorted(triggered_map.items()):
        owners = resolve_owners(rules, path)
        if required_owner in owners:
            trigger_covered += 1
        else:
            uncovered_trigger[path] = categories

    if uncovered_trigger:
        sample = ", ".join(sorted(uncovered_trigger)[:10])
        suffix = (
            f" (+{len(uncovered_trigger) - 10} more)"
            if len(uncovered_trigger) > 10
            else ""
        )
        errors.append(
            f"{len(uncovered_trigger)} of {trigger_total} TRIGGER_RULES tracked file(s) "
            f"lack {required_owner} ownership: {sample}{suffix}"
        )

    # 3. Required governance paths
    uncovered_governance: List[str] = []
    for raw_path in required_governance_paths:
        norm = normalize_repo_path(raw_path)
        owners = resolve_owners(rules, norm)
        if required_owner not in owners:
            uncovered_governance.append(norm)

    if uncovered_governance:
        errors.append(
            f"Required governance file(s) lack {required_owner} ownership: "
            + ", ".join(sorted(uncovered_governance))
        )

    # 4. Dead / nonexistent CODEOWNERS rules
    dead_rules: List[Tuple[int, str]] = []
    if check_dead_rules:
        for rule in rules:
            if not any(rule.matches(f) for f in tracked_list):
                dead_rules.append((rule.line_number, rule.raw_pattern))
        if dead_rules:
            formatted = ", ".join(f"L{ln}:{pat}" for ln, pat in dead_rules)
            errors.append(
                f"CODEOWNERS contains rule(s) matching zero tracked files: {formatted}"
            )

    return ParityReport(
        passed=len(errors) == 0,
        core_total=len(seen_core),
        core_covered=len(core_covered_set),
        uncovered_core=uncovered_core,
        missing_core_files=missing_core_files,
        trigger_total=trigger_total,
        trigger_covered=trigger_covered,
        uncovered_trigger=uncovered_trigger,
        uncovered_governance=uncovered_governance,
        dead_rules=dead_rules,
        errors=errors,
    )


def format_markdown_summary(report: ParityReport) -> str:
    lines: List[str] = [
        "## CODEOWNERS Security-Boundary Parity Gate",
        "",
        f"- **Status:** {'PASS' if report.passed else 'FAIL'}",
        f"- **Core security-boundary files covered:** {report.core_covered}/{report.core_total}",
        f"- **TRIGGER_RULES tracked files covered:** {report.trigger_covered}/{report.trigger_total}",
        f"- **Dead/unmatched CODEOWNERS rules:** {len(report.dead_rules)}",
        "",
    ]
    if report.errors:
        lines.append("### Parity Violations")
        for err in report.errors:
            lines.append(f"- {err}")
        lines.append("")
    return "\n".join(lines)


def print_report(report: ParityReport) -> None:
    print("=" * 80)
    print("HUGUR AI CODEOWNERS SECURITY-BOUNDARY PARITY GATE")
    print("=" * 80)
    print(
        f"Core security-boundary coverage : {report.core_covered}/{report.core_total}"
    )
    print(
        f"TRIGGER_RULES tracked coverage  : {report.trigger_covered}/{report.trigger_total}"
    )
    print(f"Dead/unmatched CODEOWNERS rules : {len(report.dead_rules)}")

    if report.uncovered_core:
        print("")
        print("Uncovered core security-boundary files:")
        for domain, paths in sorted(report.uncovered_core.items()):
            for path in sorted(paths):
                print(f"  - [{domain}] {path}")

    if report.uncovered_trigger:
        print("")
        print("Uncovered TRIGGER_RULES tracked files:")
        for path, cats in sorted(report.uncovered_trigger.items()):
            print(f"  - {path} [{', '.join(cats)}]")

    if report.uncovered_governance:
        print("")
        print("Uncovered governance files:")
        for path in sorted(report.uncovered_governance):
            print(f"  - {path}")

    if report.dead_rules:
        print("")
        print("Dead/unmatched CODEOWNERS rules:")
        for line_no, pattern in report.dead_rules:
            print(f"  - line {line_no}: {pattern}")

    print("")
    print("=" * 80)
    print(f"CODEOWNERS PARITY VERDICT: {'PASS' if report.passed else 'FAIL'}")
    print("=" * 80)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Fail-closed CODEOWNERS parity validator ensuring every core "
            "security-boundary file and TRIGGER_RULES tracked file is owned."
        )
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Repository root directory (default: parent of tools/).",
    )
    parser.add_argument(
        "--codeowners",
        type=Path,
        default=None,
        help="Path to CODEOWNERS file (default: <repo-root>/.github/CODEOWNERS).",
    )
    parser.add_argument(
        "--owner",
        default=REQUIRED_OWNER,
        help=f"Required code owner handle (default: {REQUIRED_OWNER}).",
    )
    parser.add_argument(
        "--summary-file",
        type=Path,
        default=None,
        help="Optional Markdown summary file (defaults to $GITHUB_STEP_SUMMARY).",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    codeowners_path = (
        args.codeowners.resolve()
        if args.codeowners is not None
        else repo_root / DEFAULT_CODEOWNERS_REL
    )

    try:
        if not codeowners_path.is_file():
            print(
                f"ERROR: CODEOWNERS file not found: {codeowners_path}",
                file=sys.stderr,
            )
            return 1
        codeowners_text = codeowners_path.read_text(encoding="utf-8")
        tracked_files = list_tracked_files(repo_root)
        report = evaluate_parity(
            codeowners_text,
            tracked_files,
            required_owner=args.owner,
        )
    except Exception as exc:
        print(f"ERROR: CODEOWNERS parity gate failed closed: {exc}", file=sys.stderr)
        return 1

    print_report(report)

    summary_path = args.summary_file
    if summary_path is None:
        env_summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if env_summary:
            summary_path = Path(env_summary)
    if summary_path is not None:
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(format_markdown_summary(report))

    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
