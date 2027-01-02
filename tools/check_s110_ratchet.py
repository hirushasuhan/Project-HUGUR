#!/usr/bin/env python3
"""Ruff S110/S112 silent-exception baseline ratchet gate for production Python modules.

Enforces two invariants:
  1. All clean and newly hardened production modules under ``research/``,
     ``desktop/``, ``packaging/``, and non-test ``tools/`` (any module absent
     from ``tools/s110_baseline.json``) must report strictly 0 ``S110``
     (try-except-pass) and ``S112`` (try-except-continue) violations.
  2. Legacy modules listed in ``tools/s110_baseline.json`` may not exceed their
     committed baseline violation count.

Frozen evaluation datasets under ``research/eval_sets/``, frozen corpus inputs
under ``tools/corpus/frozen_snapshot/``, and test files are excluded so SHA-256
dataset pins remain intact.

Strict headroom mode is enabled by default: fixing legacy violations (or removing
stale baseline entries) causes the ratchet to fail until you either run:
    python tools/check_s110_ratchet.py --update-baseline
to lock in the lower counts (and automatically promote 0-violation files to strict
checking), or pass ``--allow-headroom`` to permit unratcheted improvements.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict, cast

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASELINE_PATH = REPO_ROOT / "tools" / "s110_baseline.json"
RESEARCH_ROOT = "research"
PRODUCTION_ROOTS: tuple[str, ...] = ("research", "desktop", "packaging", "tools")
_EXCLUDED_PREFIXES: tuple[str, ...] = (
    "research/eval_sets/",
    "research/tests/",
    "desktop/tests/",
    "tools/tests/",
    "tools/corpus/frozen_snapshot/",
)
ENFORCED_RULES: tuple[str, ...] = ("S110", "S112")
PINNED_RUFF_VERSION = "0.17.8"


def _is_excluded_rel_path(rel_path: str) -> bool:
    if rel_path.startswith(_EXCLUDED_PREFIXES):
        return True
    parts = Path(rel_path).parts
    if "__pycache__" in parts or "tests" in parts:
        return True
    if Path(rel_path).name.startswith("test_"):
        return True
    return any(
        seg in parts for seg in ("node_modules", "target", "dist", "build", ".venv")
    )


def discover_production_files(repo_root: Path = REPO_ROOT) -> list[str]:
    """Return sorted POSIX-relative paths of production Python modules under PRODUCTION_ROOTS."""
    files: list[str] = []
    for root_name in PRODUCTION_ROOTS:
        root_dir = repo_root / root_name
        if not root_dir.is_dir():
            continue
        for path in sorted(root_dir.rglob("*.py")):
            rel = path.relative_to(repo_root).as_posix()
            if _is_excluded_rel_path(rel):
                continue
            files.append(rel)
    return sorted(files)


def discover_research_files(repo_root: Path = REPO_ROOT) -> list[str]:
    """Backwards-compatible alias for discover_production_files()."""
    return discover_production_files(repo_root)


def run_ruff_s110(
    files: list[str],
    repo_root: Path = REPO_ROOT,
) -> tuple[int, str, str]:
    """Run Ruff with S110 and S112 selected against the given repo-relative files."""
    ruff_exe = shutil.which("ruff")
    if not ruff_exe:
        raise RuntimeError(
            f"ruff CLI not found on PATH; install ruff=={PINNED_RUFF_VERSION}"
        )

    cmd = [
        ruff_exe,
        "check",
        "--isolated",
        "--target-version",
        "py312",
        "--no-fix",
        "--select",
        ",".join(ENFORCED_RULES),
        "--output-format",
        "json",
        *files,
    ]
    proc = subprocess.run(
        cmd,
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def parse_ruff_json(output: str, repo_root: Path = REPO_ROOT) -> dict[str, list[str]]:
    """Parse Ruff JSON output into a mapping of POSIX-relative file path -> violation lines."""
    violations_by_file: dict[str, list[str]] = defaultdict(list)
    stripped = output.strip()
    if not stripped:
        return {}
    records = json.loads(stripped)
    if not isinstance(records, list):
        raise ValueError("Unexpected Ruff JSON output: expected a list of diagnostics.")

    resolved_root = repo_root.resolve()
    for item in records:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "")
        if code not in ENFORCED_RULES:
            continue
        raw_path = str(item.get("filename") or "").replace("\\", "/")
        path_obj = Path(raw_path)
        if path_obj.is_absolute():
            try:
                rel_path = path_obj.resolve().relative_to(resolved_root).as_posix()
            except ValueError:
                rel_path = raw_path
        else:
            rel_path = raw_path.lstrip("./")
        loc = item.get("location") or {}
        row = loc.get("row", 0)
        col = loc.get("column", 0)
        message = str(item.get("message") or "")
        violations_by_file[rel_path].append(f"{rel_path}:{row}:{col}: {code} {message}")
    return dict(violations_by_file)


class BaselineMetadata(TypedDict, total=False):
    """Expected header metadata keys in ``tools/s110_baseline.json``."""

    schema_version: int
    ruff_version: str
    rules: list[str]
    production_file_count: int
    research_file_count: int
    clean_file_count: int
    legacy_file_count: int
    total_legacy_violations: int
    baseline_violations: dict[str, int]


def load_baseline_payload(
    baseline_path: Path = DEFAULT_BASELINE_PATH,
) -> BaselineMetadata:
    """Load the raw JSON payload from s110_baseline.json."""
    if not baseline_path.is_file():
        raise FileNotFoundError(f"S110/S112 baseline file not found: {baseline_path}")
    raw = json.loads(baseline_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(
            "Invalid s110_baseline.json: top-level JSON must be an object."
        )
    counts_map = raw.get("baseline_violations", {})
    if not isinstance(counts_map, dict):
        raise ValueError(
            "Invalid s110_baseline.json: 'baseline_violations' must be a dict."
        )
    return cast(BaselineMetadata, raw)


def parse_baseline_json(
    raw_text: str,
    *,
    source: str = "s110_baseline.json",
) -> dict[str, int]:
    """Parse and validate an S110/S112 baseline JSON payload (fail-closed)."""
    raw = json.loads(raw_text)
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid {source}: top-level JSON must be an object.")
    if "baseline_violations" not in raw:
        raise ValueError(
            f"Invalid {source}: missing required 'baseline_violations' mapping."
        )
    counts_map = raw["baseline_violations"]
    if not isinstance(counts_map, dict):
        raise ValueError(f"Invalid {source}: 'baseline_violations' must be a dict.")
    parsed: dict[str, int] = {}
    for k, v in counts_map.items():
        # Reject booleans explicitly because bool is a subclass of int in Python.
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise ValueError(
                f"Invalid {source}: baseline count for {k!r} must be a non-negative integer, got {v!r}."
            )
        if v > 0:
            parsed[str(k).replace("\\", "/")] = v
    return parsed


def load_baseline(baseline_path: Path = DEFAULT_BASELINE_PATH) -> dict[str, int]:
    """Load committed per-file S110/S112 baseline counts."""
    if not baseline_path.is_file():
        raise FileNotFoundError(f"S110/S112 baseline file not found: {baseline_path}")
    return parse_baseline_json(
        baseline_path.read_text(encoding="utf-8"),
        source=str(baseline_path),
    )


def load_baseline_from_git_ref(
    base_ref: str,
    baseline_rel_path: str = "tools/s110_baseline.json",
    repo_root: Path = REPO_ROOT,
) -> dict[str, int]:
    """Load S110/S112 baseline JSON from a git reference (fails closed on git/JSON error)."""
    if not base_ref or not base_ref.strip():
        raise RuntimeError("Base git ref must be non-empty.")
    norm_rel = baseline_rel_path.strip().replace("\\", "/").lstrip("/")
    if not norm_rel or any(part in ("", ".", "..") for part in norm_rel.split("/")):
        raise RuntimeError(
            "Baseline relative path must be a non-empty repo-relative path without traversal segments."
        )
    git_spec = f"{base_ref.strip()}:{norm_rel}"
    proc = subprocess.run(
        ["git", "show", git_spec],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="strict",
        check=False,
    )
    if proc.returncode != 0:
        detail = (
            proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        )
        raise RuntimeError(
            f"Failed to load {norm_rel} from git ref '{base_ref}' (failing closed): {detail}"
        )
    return parse_baseline_json(proc.stdout, source=git_spec)


def evaluate_baseline_monotonicity(
    base_baseline: dict[str, int],
    head_baseline: dict[str, int],
    *,
    base_ref: str = "",
    allow_baseline_increase: bool = False,
) -> tuple[bool, list[str]]:
    """Verify head_baseline does not increase any per-file cap or add legacy files vs base_baseline."""
    increased_caps: list[tuple[str, int, int]] = []
    added_legacy_files: list[tuple[str, int]] = []
    reduced_caps: list[tuple[str, int, int]] = []
    removed_files: list[tuple[str, int]] = []

    for rel_path, head_count in sorted(head_baseline.items()):
        if rel_path not in base_baseline:
            added_legacy_files.append((rel_path, head_count))
        else:
            base_count = base_baseline[rel_path]
            if head_count > base_count:
                increased_caps.append((rel_path, base_count, head_count))
            elif head_count < base_count:
                reduced_caps.append((rel_path, base_count, head_count))

    for rel_path, base_count in sorted(base_baseline.items()):
        if rel_path not in head_baseline:
            removed_files.append((rel_path, base_count))

    ref_label = base_ref.strip() if base_ref and base_ref.strip() else "base ref"
    lines: list[str] = [
        "=" * 80,
        f"S110/S112 BASELINE MONOTONICITY CHECK (vs {ref_label})",
        "=" * 80,
        f"Base legacy files / violations : {len(base_baseline)} / {sum(base_baseline.values())}",
        f"Head legacy files / violations : {len(head_baseline)} / {sum(head_baseline.values())}",
    ]

    if removed_files or reduced_caps:
        lines.append(
            f"Baseline reductions            : {len(reduced_caps)} reduced cap(s), "
            f"{len(removed_files)} file(s) promoted to strict 0-violation"
        )

    has_violations = bool(increased_caps or added_legacy_files)
    if not has_violations:
        lines.append("=" * 80)
        lines.append("BASELINE MONOTONICITY VERDICT: PASS")
        lines.append("=" * 80)
        return True, lines

    if allow_baseline_increase:
        lines.append("")
        lines.append(
            "AUTHORIZED BASELINE INCREASES (--allow-baseline-increase / trust-root-approved):"
        )
        for rel_path, base_cnt, head_cnt in increased_caps:
            lines.append(f"  [AUTH] {rel_path}: {base_cnt} -> {head_cnt}")
        for rel_path, head_cnt in added_legacy_files:
            lines.append(
                f"  [AUTH] {rel_path}: 0 -> {head_cnt} (newly added legacy file)"
            )
        lines.append("=" * 80)
        lines.append("BASELINE MONOTONICITY VERDICT: PASS (AUTHORIZED OVERRIDE)")
        lines.append("=" * 80)
        return True, lines

    lines.append("")
    if increased_caps:
        lines.append(
            f"INFLATED CAPS ({len(increased_caps)} file(s) raised baseline violation cap):"
        )
        for rel_path, base_cnt, head_cnt in increased_caps:
            lines.append(
                f"  [FAIL] {rel_path}: {base_cnt} -> {head_cnt} (cap increased by +{head_cnt - base_cnt})"
            )
    if added_legacy_files:
        lines.append(
            f"NEW LEGACY FILES ({len(added_legacy_files)} file(s) added to baseline):"
        )
        for rel_path, head_cnt in added_legacy_files:
            lines.append(
                f"  [FAIL] {rel_path}: 0 -> {head_cnt} (new legacy file forbidden)"
            )
    lines.append("")
    lines.append(
        "POLICY VIOLATION: tools/s110_baseline.json must be monotonically non-increasing. "
        "Fix the newly introduced S110/S112 violations instead of raising baseline caps. "
        "For planned Ruff toolchain upgrades, obtain owner review with the "
        "'trust-root-approved' label (or pass --allow-baseline-increase explicitly)."
    )
    lines.append("=" * 80)
    lines.append("BASELINE MONOTONICITY VERDICT: FAIL")
    lines.append("=" * 80)
    return False, lines


def save_baseline(
    violations_by_file: dict[str, list[str]],
    research_files: list[str],
    baseline_path: Path = DEFAULT_BASELINE_PATH,
) -> dict[str, object]:
    """Write an updated S110/S112 baseline JSON file (omitting 0-violation clean files)."""
    prod_set = set(research_files)
    counts = {
        path: len(lines)
        for path, lines in sorted(violations_by_file.items())
        if path in prod_set and len(lines) > 0
    }
    payload: dict[str, object] = {
        "schema_version": 1,
        "ruff_version": PINNED_RUFF_VERSION,
        "rules": list(ENFORCED_RULES),
        "production_file_count": len(research_files),
        "clean_file_count": len(research_files) - len(counts),
        "legacy_file_count": len(counts),
        "total_legacy_violations": sum(counts.values()),
        "baseline_violations": counts,
    }
    baseline_path.write_text(
        json.dumps(payload, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    return payload


@dataclass(frozen=True)
class RatchetConfig:
    """Configuration options for evaluating the S110/S112 baseline ratchet."""

    strict_headroom: bool = True
    baseline_metadata: BaselineMetadata | None = None


def evaluate_ratchet(
    research_files: list[str],
    violations_by_file: dict[str, list[str]],
    baseline: dict[str, int],
    *,
    config: RatchetConfig | None = None,
) -> tuple[bool, list[str]]:
    """Compare live S110/S112 violations against committed baseline counts."""
    effective_config = config if config is not None else RatchetConfig()
    strict_headroom = effective_config.strict_headroom
    baseline_metadata = effective_config.baseline_metadata
    prod_set = set(research_files)
    regressions: list[tuple[str, int, int, list[str]]] = []
    improvements: list[tuple[str, int, int]] = []
    stale_entries: list[tuple[str, int]] = []
    header_mismatches: list[str] = []
    clean_count = 0
    total_actual = 0

    for rel_path in research_files:
        actual_lines = violations_by_file.get(rel_path, [])
        actual_count = len(actual_lines)
        expected_max = baseline.get(rel_path, 0)
        total_actual += actual_count
        if actual_count == 0:
            clean_count += 1
        if actual_count > expected_max:
            regressions.append((rel_path, expected_max, actual_count, actual_lines))
        elif actual_count < expected_max:
            improvements.append((rel_path, expected_max, actual_count))

    # Catch stale baseline entries whose files were removed or renamed
    for rel_path, expected_max in sorted(baseline.items()):
        if rel_path not in prod_set:
            stale_entries.append((rel_path, expected_max))

    root_prefixes = tuple(f"{r}/" for r in PRODUCTION_ROOTS)
    for rel_path, actual_lines in sorted(violations_by_file.items()):
        if rel_path not in prod_set and rel_path.startswith(root_prefixes):
            if _is_excluded_rel_path(rel_path):
                continue
            if actual_lines:
                expected_max = baseline.get(rel_path, 0)
                if len(actual_lines) > expected_max:
                    regressions.append(
                        (rel_path, expected_max, len(actual_lines), actual_lines)
                    )

    if baseline_metadata is not None:
        count_key = (
            "production_file_count"
            if "production_file_count" in baseline_metadata
            or "research_file_count" not in baseline_metadata
            else "research_file_count"
        )
        expected_headers: dict[str, int] = {
            count_key: len(research_files),
            "clean_file_count": clean_count,
            "legacy_file_count": len(research_files) - clean_count,
            "total_legacy_violations": total_actual,
        }
        for key, expected_val in expected_headers.items():
            raw_val = baseline_metadata.get(key)
            if (
                not isinstance(raw_val, int)
                or isinstance(raw_val, bool)
                or raw_val != expected_val
            ):
                header_mismatches.append(
                    f"  - {key}: baseline={raw_val!r}, live={expected_val}"
                )

    # Track headroom on surviving files separately from baseline debt removed via deleted/moved files.
    headroom_points = sum(old_cnt - new_cnt for _, old_cnt, new_cnt in improvements)
    stale_entry_points = sum(cnt for _, cnt in stale_entries)

    lines: list[str] = [
        "=" * 80,
        f"RUFF S110/S112 SILENT-EXCEPTION RATCHET GATE (ruff=={PINNED_RUFF_VERSION})",
        "=" * 80,
        f"Production modules checked   : {len(research_files)}",
        f"Strict 0-violation clean     : {clean_count}",
        f"Total legacy S110/S112 count : {total_actual} (baseline cap: {sum(baseline.values())})",
        f"Strict headroom mode         : {'ENABLED' if strict_headroom else 'DISABLED'}",
    ]

    if improvements:
        lines.append("")
        status_label = "STALE HEADROOM" if strict_headroom else "IMPROVEMENTS"
        lines.append(
            f"{status_label} ({len(improvements)} file(s), {headroom_points} headroom point(s) below baseline; "
            "run `python tools/check_s110_ratchet.py --update-baseline` to lock in):"
        )
        for rel_path, old_cnt, new_cnt in improvements:
            promo = " [PROMOTED TO STRICT 0-VIOLATION]" if new_cnt == 0 else ""
            lines.append(f"  - {rel_path}: {old_cnt} -> {new_cnt}{promo}")

    if stale_entries:
        lines.append("")
        lines.append(
            f"STALE BASELINE ENTRIES ({len(stale_entries)} file(s), {stale_entry_points} removed baseline violation(s) "
            "no longer in discovered research files; "
            "run `python tools/check_s110_ratchet.py --update-baseline` to prune):"
        )
        for rel_path, old_cnt in stale_entries:
            lines.append(f"  - {rel_path}: baseline {old_cnt} (file absent)")

    if header_mismatches:
        lines.append("")
        lines.append(
            "STALE BASELINE HEADER (header counts drifted from discovered research files; "
            "run `python tools/check_s110_ratchet.py --update-baseline` to refresh):"
        )
        lines.extend(header_mismatches)

    if regressions:
        lines.append("")
        lines.append(f"REGRESSIONS ({len(regressions)} file(s) exceeded baseline):")
        for rel_path, old_cnt, new_cnt, err_lines in regressions:
            status = "STRICT 0-VIOLATION" if old_cnt == 0 else f"baseline {old_cnt}"
            lines.append(
                f"  [FAIL] {rel_path}: {new_cnt} violation(s) (allowed: {status})"
            )
            for err in err_lines[:20]:
                lines.append(f"         {err}")
            if len(err_lines) > 20:
                lines.append(
                    f"         ... and {len(err_lines) - 20} more violation(s)"
                )

    has_headroom_failure = strict_headroom and bool(
        improvements or stale_entries or header_mismatches
    )
    if regressions or has_headroom_failure:
        lines.append("=" * 80)
        lines.append("S110/S112 RATCHET VERDICT: FAIL")
        lines.append("=" * 80)
        return False, lines

    lines.append("=" * 80)
    lines.append("S110/S112 RATCHET VERDICT: PASS")
    lines.append("=" * 80)
    return True, lines


def _scan_research_violations(
    repo_root: Path,
) -> tuple[list[str], dict[str, list[str]]] | None:
    """Discover production research/ files and run Ruff S110/S112 checks."""
    research_files = discover_research_files(repo_root)
    if not research_files:
        print(
            "ERROR: No production research/ Python files discovered.",
            file=sys.stderr,
        )
        return None

    rc, stdout, stderr = run_ruff_s110(research_files, repo_root=repo_root)
    # Ruff returns 0 (no violations), 1 (violations found), or 2 (fatal/config error).
    if rc not in (0, 1):
        print(
            f"ERROR: ruff exited with fatal code {rc}:\n{stderr}\n{stdout}",
            file=sys.stderr,
        )
        return None

    return research_files, parse_ruff_json(stdout, repo_root=repo_root)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Enforce zero Ruff S110/S112 violations on clean/hardened research/ modules "
            "and a non-increasing baseline ratchet on legacy research/ modules. "
            "Strict headroom mode is enabled by default: after fixing violations, run "
            "--update-baseline to lock in lower counts or pass --allow-headroom."
        )
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Repository root directory (default: parent of tools/).",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help="Path to s110_baseline.json (default: <repo-root>/tools/s110_baseline.json).",
    )
    parser.add_argument(
        "--update-baseline",
        action="store_true",
        help="Regenerate tools/s110_baseline.json from current Ruff S110/S112 output.",
    )
    parser.add_argument(
        "--allow-headroom",
        action="store_true",
        help=(
            "Disable default strict headroom mode (required if you fixed violations "
            "without running --update-baseline, or to tolerate stale header counts)."
        ),
    )
    parser.add_argument(
        "--base-ref",
        default=None,
        help=(
            "Git base reference (e.g. origin/master or PR base SHA) to verify "
            "that tools/s110_baseline.json did not raise any per-file cap or "
            "add new legacy files."
        ),
    )
    parser.add_argument(
        "--allow-baseline-increase",
        action="store_true",
        help=(
            "Explicitly authorize baseline cap increases during a planned Ruff "
            "toolchain upgrade (used in CI when 'trust-root-approved' is applied)."
        ),
    )
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    baseline_path = (
        args.baseline.resolve()
        if args.baseline is not None
        else repo_root / "tools" / "s110_baseline.json"
    )

    try:
        if args.update_baseline:
            scan_result = _scan_research_violations(repo_root)
            if scan_result is None:
                return 1
            research_files, violations_by_file = scan_result
            payload = save_baseline(
                violations_by_file,
                research_files,
                baseline_path=baseline_path,
            )
            print(
                f"Updated {baseline_path}: "
                f"{payload['clean_file_count']} clean files, "
                f"{payload['legacy_file_count']} legacy files, "
                f"{payload['total_legacy_violations']} total legacy S110/S112 violations."
            )
            return 0

        baseline = load_baseline(baseline_path)
        baseline_payload = load_baseline_payload(baseline_path)
        if args.base_ref is not None:
            try:
                baseline_rel_path = baseline_path.relative_to(repo_root).as_posix()
            except ValueError:
                baseline_rel_path = "tools/s110_baseline.json"
            base_baseline = load_baseline_from_git_ref(
                args.base_ref,
                baseline_rel_path=baseline_rel_path,
                repo_root=repo_root,
            )
            mono_ok, mono_lines = evaluate_baseline_monotonicity(
                base_baseline,
                baseline,
                base_ref=args.base_ref,
                allow_baseline_increase=args.allow_baseline_increase,
            )
            print("\n".join(mono_lines))
            if not mono_ok:
                return 1

        scan_result = _scan_research_violations(repo_root)
        if scan_result is None:
            return 1
        research_files, violations_by_file = scan_result

        passed, report_lines = evaluate_ratchet(
            research_files,
            violations_by_file,
            baseline,
            config=RatchetConfig(
                strict_headroom=not args.allow_headroom,
                baseline_metadata=baseline_payload,
            ),
        )
        print("\n".join(report_lines))
        return 0 if passed else 1
    except Exception as exc:
        print(f"ERROR: S110/S112 ratchet check failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
