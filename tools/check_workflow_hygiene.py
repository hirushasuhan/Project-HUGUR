#!/usr/bin/env python3
"""Stdlib-only GitHub Actions workflow hygiene guard for HUGUR AI (PAI).

Scans every ``.yml`` and ``.yaml`` file under ``.github/workflows/`` and fails
closed (exit code 1) on any of the following violations:

1. ``unpinned-action``: Any external ``uses:`` reference (step-level or
   job-level) that does not pin a full 40-character hexadecimal commit SHA.
   Local reusable workflows and composite actions starting with ``./.github/``
   are allowed.
2. ``missing-timeout`` / ``invalid-timeout``: Any runnable job under ``jobs:``
   (i.e. a job that does not declare a job-level ``uses:`` reusable workflow
   call) that omits ``timeout-minutes`` or sets a non-integer / out-of-range
   value (must be an integer in ``1..360``).
3. ``inline-run-expression``: Any ``run:`` step (single-line or block scalar)
   that interpolates ``${{ ... }}`` directly in shell commands instead of
   passing the value through step ``env:``.

Uses only Python 3.12 standard library modules so it runs identically offline in
CI and local pre-commit hooks without third-party dependencies.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_WORKFLOWS_REL = Path(".github") / "workflows"
MAX_TIMEOUT_MINUTES = 360

# External action or reusable workflow reference pinned to a 40-char commit SHA:
#   owner/repo@<40-hex>
#   owner/repo/path/to/action@<40-hex>
_PINNED_EXTERNAL_USES_RE = re.compile(
    r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_./-]+)?@[0-9a-fA-F]{40}$"
)
_LOCAL_USES_PREFIX = "./.github/"

_JOBS_HEADER_RE = re.compile(r"^jobs:\s*(?:#.*)?$")
_MAPPING_KEY_RE = re.compile(r"^([ \t]*)([A-Za-z0-9_.-]+):(?:\s*(.*))?$")
_USES_LINE_RE = re.compile(r"^([ \t]*(?:-[ \t]+)?)uses:[ \t]*(.*)$")
_RUN_LINE_RE = re.compile(r"^([ \t]*(?:-[ \t]+)?)run:[ \t]*(.*)$")
_TIMEOUT_LINE_RE = re.compile(r"^([ \t]*)timeout-minutes:[ \t]*(.*)$")
_BLOCK_SCALAR_RE = re.compile(r"^[|>][+-]?\d*[+-]?\s*(?:#.*)?$")


@dataclass(frozen=True)
class Violation:
    rel_path: str
    line: int
    rule: str
    message: str


@dataclass
class _JobState:
    job_id: str
    line: int
    prop_indent: int | None = None
    has_runs_on: bool = False
    has_job_uses: bool = False
    timeout_line: int | None = None
    timeout_raw: str | None = None


def _strip_yaml_scalar(raw: str) -> str:
    """Extract a scalar YAML value, stripping surrounding quotes and comments."""
    val = raw.strip()
    if not val:
        return ""
    if val[0] in ('"', "'"):
        quote = val[0]
        end = val.find(quote, 1)
        if end != -1:
            return val[1:end].strip()
        return val[1:].strip()
    # Unquoted scalar: strip trailing YAML comment preceded by whitespace or at start
    if val.startswith("#"):
        return ""
    comment_match = re.search(r"\s#", val)
    if comment_match:
        val = val[: comment_match.start()]
    return val.strip()


def _is_valid_uses_ref(ref: str) -> bool:
    """Return True if ``ref`` is a local ./.github/ ref or 40-char SHA-pinned external ref."""
    if not ref:
        return False
    if ref.startswith(_LOCAL_USES_PREFIX):
        return len(ref) > len(_LOCAL_USES_PREFIX)
    return bool(_PINNED_EXTERNAL_USES_RE.fullmatch(ref))


def _finalize_job(rel_path: str, job: _JobState, violations: list[Violation]) -> None:
    """Validate job-level timeout-minutes for a completed job block."""
    # Reusable workflow caller jobs (job-level `uses:` without `runs-on:`) are
    # exempt from job-level `timeout-minutes` (GitHub Actions disallows it).
    if job.has_job_uses and not job.has_runs_on:
        return

    if job.timeout_line is None or job.timeout_raw is None:
        violations.append(
            Violation(
                rel_path=rel_path,
                line=job.line,
                rule="missing-timeout",
                message=(
                    f"Runnable job {job.job_id!r} is missing a job-level "
                    f"'timeout-minutes' setting (positive integer 1..{MAX_TIMEOUT_MINUTES})."
                ),
            )
        )
        return

    raw_value = _strip_yaml_scalar(job.timeout_raw)
    if not re.fullmatch(r"\d+", raw_value):
        violations.append(
            Violation(
                rel_path=rel_path,
                line=job.timeout_line,
                rule="invalid-timeout",
                message=(
                    f"Runnable job {job.job_id!r} has non-integer "
                    f"timeout-minutes: {raw_value!r}."
                ),
            )
        )
        return

    minutes = int(raw_value)
    if minutes <= 0 or minutes > MAX_TIMEOUT_MINUTES:
        violations.append(
            Violation(
                rel_path=rel_path,
                line=job.timeout_line,
                rule="invalid-timeout",
                message=(
                    f"Runnable job {job.job_id!r} has out-of-range "
                    f"timeout-minutes: {minutes} (expected 1..{MAX_TIMEOUT_MINUTES})."
                ),
            )
        )


def scan_workflow_source(rel_path: str, source: str) -> list[Violation]:
    """Scan a single GitHub Actions workflow YAML file for hygiene violations."""
    violations: list[Violation] = []
    lines = source.splitlines()

    in_run_block = False
    run_key_indent = 0

    in_jobs = False
    job_indent: int | None = None
    current_job: _JobState | None = None

    for line_no, raw_line in enumerate(lines, start=1):
        expanded = raw_line.expandtabs(2)
        stripped = expanded.lstrip(" ")
        indent = len(expanded) - len(stripped)

        # 1. Track active multiline `run:` block bodies first so shell/Python
        #    contents never interfere with YAML structure or `uses:` checks.
        if in_run_block:
            if stripped == "" or indent > run_key_indent:
                if "${{" in expanded:
                    violations.append(
                        Violation(
                            rel_path=rel_path,
                            line=line_no,
                            rule="inline-run-expression",
                            message=(
                                "Inline '${{ ... }}' expression inside 'run:' block; "
                                "pass via step 'env:' and reference the environment variable."
                            ),
                        )
                    )
                continue
            in_run_block = False

        if not stripped or stripped.startswith("#"):
            continue

        # 2. Track top-level `jobs:` section and per-job boundaries.
        if indent == 0:
            if current_job is not None:
                _finalize_job(rel_path, current_job, violations)
                current_job = None
            in_jobs = bool(_JOBS_HEADER_RE.match(expanded))
            job_indent = None
            if in_jobs:
                continue

        if in_jobs:
            if job_indent is None:
                m_job = _MAPPING_KEY_RE.match(expanded)
                if m_job and indent > 0:
                    job_indent = indent
                    current_job = _JobState(job_id=m_job.group(2), line=line_no)
                    continue
            elif indent == job_indent:
                if current_job is not None:
                    _finalize_job(rel_path, current_job, violations)
                    current_job = None
                m_job = _MAPPING_KEY_RE.match(expanded)
                if m_job:
                    current_job = _JobState(job_id=m_job.group(2), line=line_no)
                    continue
            elif current_job is not None and indent > job_indent:
                if current_job.prop_indent is None:
                    current_job.prop_indent = indent
                if indent == current_job.prop_indent:
                    if re.match(r"^[ \t]*runs-on:[ \t]*\S", expanded):
                        current_job.has_runs_on = True
                    elif re.match(r"^[ \t]*uses:[ \t]*\S", expanded):
                        current_job.has_job_uses = True
                    else:
                        m_timeout = _TIMEOUT_LINE_RE.match(expanded)
                        if m_timeout:
                            current_job.timeout_line = line_no
                            current_job.timeout_raw = m_timeout.group(2)

        # 3. Check `run:` steps (single-line and block-scalar headers).
        m_run = _RUN_LINE_RE.match(expanded)
        if m_run:
            rest = m_run.group(2).strip()
            key_col = len(m_run.group(1))
            if _BLOCK_SCALAR_RE.match(rest):
                in_run_block = True
                run_key_indent = key_col
            else:
                if "${{" in rest:
                    violations.append(
                        Violation(
                            rel_path=rel_path,
                            line=line_no,
                            rule="inline-run-expression",
                            message=(
                                "Inline '${{ ... }}' expression in 'run:' command; "
                                "pass via step 'env:' and reference the environment variable."
                            ),
                        )
                    )
                # Also handle multi-line plain/quoted scalar continuation lines
                # indented deeper than the `run:` key.
                in_run_block = True
                run_key_indent = key_col
            continue

        # 4. Check `uses:` references (both step-level and job-level).
        m_uses = _USES_LINE_RE.match(expanded)
        if m_uses:
            ref = _strip_yaml_scalar(m_uses.group(2))
            if not _is_valid_uses_ref(ref):
                violations.append(
                    Violation(
                        rel_path=rel_path,
                        line=line_no,
                        rule="unpinned-action",
                        message=(
                            f"External 'uses:' reference {ref!r} is not pinned to a "
                            "40-character commit SHA (or local './.github/' path)."
                        ),
                    )
                )

    if current_job is not None:
        _finalize_job(rel_path, current_job, violations)

    violations.sort(key=lambda v: (v.rel_path, v.line, v.rule))
    return violations


def discover_workflow_files(workflows_dir: Path) -> list[Path]:
    """Return sorted ``.yml`` and ``.yaml`` files under ``workflows_dir``."""
    if not workflows_dir.is_dir():
        return []
    return sorted(
        p
        for p in workflows_dir.iterdir()
        if p.is_file() and p.suffix.lower() in (".yml", ".yaml")
    )


def audit_workflows(
    repo_root: Path = REPO_ROOT,
    workflows_dir: Path | None = None,
) -> tuple[bool, list[Violation], int]:
    """Audit all GitHub Actions workflow files under ``repo_root``.

    Returns ``(passed, violations, scanned_count)``. Fails closed when the
    workflows directory is missing, empty, or contains unreadable UTF-8 files.
    """
    resolved_root = Path(repo_root).resolve()
    target_dir = (
        Path(workflows_dir).resolve()
        if workflows_dir is not None
        else resolved_root / DEFAULT_WORKFLOWS_REL
    )

    if not target_dir.is_dir():
        rel_dir = (
            target_dir.relative_to(resolved_root).as_posix()
            if target_dir.is_relative_to(resolved_root)
            else str(target_dir)
        )
        return (
            False,
            [
                Violation(
                    rel_path=rel_dir,
                    line=1,
                    rule="missing-workflows-dir",
                    message=f"Workflows directory not found: {target_dir}",
                )
            ],
            0,
        )

    workflow_files = discover_workflow_files(target_dir)
    if not workflow_files:
        rel_dir = (
            target_dir.relative_to(resolved_root).as_posix()
            if target_dir.is_relative_to(resolved_root)
            else str(target_dir)
        )
        return (
            False,
            [
                Violation(
                    rel_path=rel_dir,
                    line=1,
                    rule="no-workflows-found",
                    message=f"No .yml/.yaml workflow files found in {target_dir}",
                )
            ],
            0,
        )

    violations: list[Violation] = []
    for wf_path in workflow_files:
        rel_path = (
            wf_path.relative_to(resolved_root).as_posix()
            if wf_path.is_relative_to(resolved_root)
            else wf_path.name
        )
        try:
            source = wf_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            violations.append(
                Violation(
                    rel_path=rel_path,
                    line=1,
                    rule="unreadable-workflow",
                    message=f"Failed to read workflow file as UTF-8: {exc}",
                )
            )
            continue
        violations.extend(scan_workflow_source(rel_path, source))

    violations.sort(key=lambda v: (v.rel_path, v.line, v.rule))
    return len(violations) == 0, violations, len(workflow_files)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Verify GitHub Actions workflow hygiene: 40-char SHA action pins, "
            "runnable job timeout-minutes, and no inline ${{ ... }} in run: blocks."
        )
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Repository root directory (default: auto-detected).",
    )
    parser.add_argument(
        "--workflows-dir",
        type=Path,
        default=None,
        help="Optional explicit path to the workflows directory.",
    )
    args = parser.parse_args(argv)

    passed, violations, scanned = audit_workflows(
        repo_root=args.repo_root,
        workflows_dir=args.workflows_dir,
    )

    if passed:
        print(
            f"WORKFLOW HYGIENE AUDIT: PASS "
            f"({scanned} workflow file(s) scanned, 0 violations)"
        )
        return 0

    print(
        f"WORKFLOW HYGIENE AUDIT: FAIL "
        f"({len(violations)} violation(s) across {scanned} workflow file(s))",
        file=sys.stderr,
    )
    for v in violations:
        print(f"  {v.rel_path}:{v.line}: [{v.rule}] {v.message}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
