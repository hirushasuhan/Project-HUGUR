#!/usr/bin/env python3
"""Mypy baseline ratchet gate for production Python modules (research/, desktop/, packaging/, non-test tools/, and .github/scripts/).

Enforces two invariants:
  1. All clean and newly fixed production modules (any module absent from
     ``tools/mypy_baseline.json``) must report strictly 0 mypy errors.
  2. Legacy production modules listed in ``tools/mypy_baseline.json`` may not
     exceed their committed baseline error count.

When legacy errors are fixed, run:
    python tools/check_mypy_ratchet.py --update-baseline
to lock in the lower counts (and automatically promote 0-error files to strict checking).
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASELINE_PATH = REPO_ROOT / "tools" / "mypy_baseline.json"
PRODUCTION_ROOTS: tuple[str, ...] = (
    "research",
    "desktop",
    "packaging",
    "tools",
    ".github/scripts",
)
_EXCLUDED_PREFIXES: tuple[str, ...] = (
    "research/eval_sets/",
    "research/tests/",
    "desktop/tests/",
    "tools/tests/",
    "tools/corpus/frozen_snapshot/",
)
PINNED_MYPY_VERSION = "2.5.0"

_ERROR_LINE_RE = re.compile(r"^([^:]+\.py):(\d+)(?::\d+)?:\s*error:\s*(.*)$")


def discover_production_files(repo_root: Path = REPO_ROOT) -> list[str]:
    """Return sorted POSIX-relative paths of production Python modules."""
    files: list[str] = []
    for root_name in PRODUCTION_ROOTS:
        root_dir = repo_root / root_name
        if not root_dir.is_dir():
            continue
        for path in sorted(root_dir.rglob("*.py")):
            rel = path.relative_to(repo_root).as_posix()
            parts = path.relative_to(repo_root).parts
            if "__pycache__" in parts:
                continue
            if rel.startswith(_EXCLUDED_PREFIXES):
                continue
            if path.name.startswith("test_") or "tests" in parts:
                continue
            if any(
                seg in parts
                for seg in ("node_modules", "target", "dist", "build", ".venv")
            ):
                continue
            files.append(rel)
    return sorted(files)


def parse_mypy_errors(output: str, repo_root: Path = REPO_ROOT) -> dict[str, list[str]]:
    """Parse mypy stdout into a mapping of POSIX-relative file path -> error lines."""
    errors_by_file: dict[str, list[str]] = defaultdict(list)
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        # Normalize Windows backslashes before matching.
        norm_line = line.replace("\\", "/")
        m = _ERROR_LINE_RE.match(norm_line)
        if not m:
            continue
        raw_path = m.group(1)
        path_obj = Path(raw_path)
        if path_obj.is_absolute():
            try:
                rel_path = (
                    path_obj.resolve().relative_to(repo_root.resolve()).as_posix()
                )
            except ValueError:
                rel_path = raw_path
        else:
            rel_path = raw_path.lstrip("./")
        errors_by_file[rel_path].append(norm_line)
    return dict(errors_by_file)


def run_mypy(
    files: list[str],
    repo_root: Path = REPO_ROOT,
    config_file: Path | None = None,
) -> tuple[int, str, str]:
    """Run mypy against the given repo-relative files."""
    mypy_exe = shutil.which("mypy")
    if not mypy_exe:
        raise RuntimeError(
            f"mypy CLI not found on PATH; install mypy=={PINNED_MYPY_VERSION}"
        )

    cfg = config_file if config_file is not None else repo_root / "pyproject.toml"
    cmd = [
        mypy_exe,
        "--config-file",
        str(cfg),
        "--platform",
        "linux",
        "--no-error-summary",
        "--no-color-output",
        "--show-error-codes",
        "--hide-error-context",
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


def load_baseline_payload(
    baseline_path: Path = DEFAULT_BASELINE_PATH,
) -> dict[str, object]:
    """Load the raw JSON payload from mypy_baseline.json."""
    if not baseline_path.is_file():
        raise FileNotFoundError(f"Mypy baseline file not found: {baseline_path}")
    raw = json.loads(baseline_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(
            "Invalid mypy_baseline.json: top-level JSON must be an object."
        )
    errors_map = raw.get("baseline_errors", {})
    if not isinstance(errors_map, dict):
        raise ValueError(
            "Invalid mypy_baseline.json: 'baseline_errors' must be a dict."
        )
    return raw


def parse_baseline_json(
    raw_text: str,
    *,
    source: str = "mypy_baseline.json",
) -> dict[str, int]:
    """Parse and validate a mypy baseline JSON payload (fail-closed)."""
    raw = json.loads(raw_text)
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid {source}: top-level JSON must be an object.")
    if "baseline_errors" not in raw:
        raise ValueError(
            f"Invalid {source}: missing required 'baseline_errors' mapping."
        )
    errors_map = raw["baseline_errors"]
    if not isinstance(errors_map, dict):
        raise ValueError(f"Invalid {source}: 'baseline_errors' must be a dict.")
    parsed: dict[str, int] = {}
    for k, v in errors_map.items():
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise ValueError(
                f"Invalid {source}: baseline count for {k!r} must be a non-negative integer, got {v!r}."
            )
        if v > 0:
            parsed[str(k).replace("\\", "/")] = v
    return parsed


def load_baseline(baseline_path: Path = DEFAULT_BASELINE_PATH) -> dict[str, int]:
    """Load committed per-file mypy error baseline counts."""
    if not baseline_path.is_file():
        raise FileNotFoundError(f"Mypy baseline file not found: {baseline_path}")
    return parse_baseline_json(
        baseline_path.read_text(encoding="utf-8"),
        source=str(baseline_path),
    )


def load_baseline_from_git_ref(
    base_ref: str,
    baseline_rel_path: str = "tools/mypy_baseline.json",
    repo_root: Path = REPO_ROOT,
) -> dict[str, int]:
    """Load mypy baseline JSON from a git reference (fails closed on git/JSON error)."""
    if not base_ref or not base_ref.strip():
        raise RuntimeError("Base git ref must be non-empty.")
    norm_rel = baseline_rel_path.strip().replace("\\", "/").lstrip("/")
    if not norm_rel:
        raise RuntimeError("Baseline relative path must be non-empty.")
    git_spec = f"{base_ref.strip()}:{norm_rel}"
    proc = subprocess.run(
        ["git", "show", git_spec],
        cwd=repo_root,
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
        f"MYPY BASELINE MONOTONICITY CHECK (vs {ref_label})",
        "=" * 80,
        f"Base legacy files / errors : {len(base_baseline)} / {sum(base_baseline.values())}",
        f"Head legacy files / errors : {len(head_baseline)} / {sum(head_baseline.values())}",
    ]

    if removed_files or reduced_caps:
        lines.append(
            f"Baseline reductions        : {len(reduced_caps)} reduced cap(s), "
            f"{len(removed_files)} file(s) promoted to strict 0-error"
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
            f"INFLATED CAPS ({len(increased_caps)} file(s) raised baseline error cap):"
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
        "POLICY VIOLATION: tools/mypy_baseline.json must be monotonically non-increasing. "
        "Fix the newly introduced mypy errors instead of raising baseline caps. "
        "For planned mypy toolchain upgrades, obtain owner review with the "
        "'trust-root-approved' label (or pass --allow-baseline-increase explicitly)."
    )
    lines.append("=" * 80)
    lines.append("BASELINE MONOTONICITY VERDICT: FAIL")
    lines.append("=" * 80)
    return False, lines


def save_baseline(
    errors_by_file: dict[str, list[str]],
    production_files: list[str],
    baseline_path: Path = DEFAULT_BASELINE_PATH,
) -> dict[str, object]:
    """Write an updated mypy baseline JSON file (omitting 0-error clean files)."""
    prod_set = set(production_files)
    counts = {
        path: len(lines)
        for path, lines in sorted(errors_by_file.items())
        if path in prod_set and len(lines) > 0
    }
    payload: dict[str, object] = {
        "schema_version": 1,
        "mypy_version": PINNED_MYPY_VERSION,
        "python_version": "3.12",
        "production_file_count": len(production_files),
        "clean_file_count": len(production_files) - len(counts),
        "legacy_file_count": len(counts),
        "total_legacy_errors": sum(counts.values()),
        "baseline_errors": counts,
    }
    baseline_path.write_text(
        json.dumps(payload, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    return payload


def evaluate_ratchet(
    production_files: list[str],
    errors_by_file: dict[str, list[str]],
    baseline: dict[str, int],
    *,
    strict_headroom: bool = True,
    baseline_metadata: dict[str, object] | None = None,
) -> tuple[bool, list[str]]:
    """Compare live mypy errors against committed baseline counts."""
    prod_set = set(production_files)
    regressions: list[tuple[str, int, int, list[str]]] = []
    improvements: list[tuple[str, int, int]] = []
    stale_entries: list[tuple[str, int]] = []
    header_mismatches: list[str] = []
    clean_count = 0
    total_actual = 0

    for rel_path in production_files:
        actual_lines = errors_by_file.get(rel_path, [])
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

    # Also catch any error emitted for an unexpected file outside baseline
    root_prefixes = tuple(f"{r}/" for r in PRODUCTION_ROOTS)
    for rel_path, actual_lines in sorted(errors_by_file.items()):
        if rel_path not in prod_set and rel_path.startswith(root_prefixes):
            parts = Path(rel_path).parts
            if (
                rel_path.startswith(_EXCLUDED_PREFIXES)
                or Path(rel_path).name.startswith("test_")
                or "tests" in parts
            ):
                continue
            if actual_lines:
                expected_max = baseline.get(rel_path, 0)
                if len(actual_lines) > expected_max:
                    regressions.append(
                        (rel_path, expected_max, len(actual_lines), actual_lines)
                    )

    if baseline_metadata is not None:
        expected_headers: dict[str, int] = {
            "production_file_count": len(production_files),
            "clean_file_count": clean_count,
            "legacy_file_count": len(production_files) - clean_count,
            "total_legacy_errors": total_actual,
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

    headroom_points = sum(
        old_cnt - new_cnt for _, old_cnt, new_cnt in improvements
    ) + sum(cnt for _, cnt in stale_entries)

    lines: list[str] = [
        "=" * 80,
        f"MYPY BASELINE RATCHET GATE (mypy=={PINNED_MYPY_VERSION}, Python 3.12)",
        "=" * 80,
        f"Production modules checked : {len(production_files)}",
        f"Strict 0-error clean files : {clean_count}",
        f"Total legacy mypy errors   : {total_actual} (baseline cap: {sum(baseline.values())})",
        f"Strict headroom mode       : {'ENABLED' if strict_headroom else 'DISABLED'}",
    ]

    if improvements:
        lines.append("")
        status_label = "STALE HEADROOM" if strict_headroom else "IMPROVEMENTS"
        lines.append(
            f"{status_label} ({len(improvements)} file(s), {headroom_points} headroom point(s) below baseline; "
            "run `python tools/check_mypy_ratchet.py --update-baseline` to lock in):"
        )
        for rel_path, old_cnt, new_cnt in improvements:
            promo = " [PROMOTED TO STRICT 0-ERROR]" if new_cnt == 0 else ""
            lines.append(f"  - {rel_path}: {old_cnt} -> {new_cnt}{promo}")

    if stale_entries:
        lines.append("")
        lines.append(
            f"STALE BASELINE ENTRIES ({len(stale_entries)} file(s) no longer in discovered production files; "
            "run `python tools/check_mypy_ratchet.py --update-baseline` to prune):"
        )
        for rel_path, old_cnt in stale_entries:
            lines.append(f"  - {rel_path}: baseline {old_cnt} (file absent)")

    if header_mismatches:
        lines.append("")
        lines.append(
            "STALE BASELINE HEADER (header counts drifted from discovered production files; "
            "run `python tools/check_mypy_ratchet.py --update-baseline` to refresh):"
        )
        lines.extend(header_mismatches)

    if regressions:
        lines.append("")
        lines.append(f"REGRESSIONS ({len(regressions)} file(s) exceeded baseline):")
        for rel_path, old_cnt, new_cnt, err_lines in regressions:
            status = "STRICT 0-ERROR" if old_cnt == 0 else f"baseline {old_cnt}"
            lines.append(f"  [FAIL] {rel_path}: {new_cnt} error(s) (allowed: {status})")
            for err in err_lines[:20]:
                lines.append(f"         {err}")
            if len(err_lines) > 20:
                lines.append(f"         ... and {len(err_lines) - 20} more error(s)")

    has_headroom_failure = strict_headroom and bool(
        improvements or stale_entries or header_mismatches
    )
    if regressions or has_headroom_failure:
        lines.append("=" * 80)
        lines.append("MYPY RATCHET VERDICT: FAIL")
        lines.append("=" * 80)
        return False, lines

    lines.append("=" * 80)
    lines.append("MYPY RATCHET VERDICT: PASS")
    lines.append("=" * 80)
    return True, lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Enforce mypy zero-error checking on clean modules and a ratchet on legacy modules."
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
        help="Path to mypy_baseline.json (default: <repo-root>/tools/mypy_baseline.json).",
    )
    parser.add_argument(
        "--update-baseline",
        action="store_true",
        help="Regenerate tools/mypy_baseline.json from current mypy output.",
    )
    parser.add_argument(
        "--allow-headroom",
        action="store_true",
        help="Allow live errors below baseline caps and stale header counts without failing.",
    )
    parser.add_argument(
        "--base-ref",
        default=None,
        help=(
            "Git base reference (e.g. origin/master or PR base SHA) to verify "
            "that tools/mypy_baseline.json did not raise any per-file cap or "
            "add new legacy files."
        ),
    )
    parser.add_argument(
        "--allow-baseline-increase",
        action="store_true",
        help=(
            "Explicitly authorize baseline cap increases during a planned mypy "
            "toolchain upgrade (used in CI when 'trust-root-approved' is applied)."
        ),
    )
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    baseline_path = (
        args.baseline.resolve()
        if args.baseline is not None
        else repo_root / "tools" / "mypy_baseline.json"
    )

    try:
        baseline: dict[str, int] | None = None
        if not args.update_baseline:
            baseline = load_baseline(baseline_path)
            if args.base_ref is not None:
                try:
                    baseline_rel_path = baseline_path.relative_to(repo_root).as_posix()
                except ValueError:
                    baseline_rel_path = "tools/mypy_baseline.json"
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

        production_files = discover_production_files(repo_root)
        if not production_files:
            print("ERROR: No production Python files discovered.", file=sys.stderr)
            return 1

        rc, stdout, stderr = run_mypy(production_files, repo_root=repo_root)
        # mypy returns 0 (clean), 1 (type errors), or 2 (fatal/crash/config error)
        if rc not in (0, 1):
            print(
                f"ERROR: mypy exited with fatal code {rc}:\n{stderr}\n{stdout}",
                file=sys.stderr,
            )
            return 1

        errors_by_file = parse_mypy_errors(stdout, repo_root=repo_root)

        if args.update_baseline:
            payload = save_baseline(
                errors_by_file,
                production_files,
                baseline_path=baseline_path,
            )
            print(
                f"Updated {baseline_path}: "
                f"{payload['clean_file_count']} clean files, "
                f"{payload['legacy_file_count']} legacy files, "
                f"{payload['total_legacy_errors']} total legacy errors."
            )
            return 0

        baseline_payload = load_baseline_payload(baseline_path)
        assert baseline is not None
        passed, report_lines = evaluate_ratchet(
            production_files,
            errors_by_file,
            baseline,
            strict_headroom=not args.allow_headroom,
            baseline_metadata=baseline_payload,
        )
        print("\n".join(report_lines))
        return 0 if passed else 1
    except Exception as exc:
        print(f"ERROR: Mypy ratchet check failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
