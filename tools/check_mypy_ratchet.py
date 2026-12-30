#!/usr/bin/env python3
"""Mypy baseline ratchet gate for production Python modules (research/ and desktop/).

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
PRODUCTION_ROOTS: tuple[str, ...] = ("research", "desktop")
PINNED_MYPY_VERSION = "2.4.1"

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
            if rel.startswith("research/eval_sets/") or rel.startswith(
                "research/tests/"
            ):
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


def load_baseline(baseline_path: Path = DEFAULT_BASELINE_PATH) -> dict[str, int]:
    """Load committed per-file mypy error baseline counts."""
    raw = load_baseline_payload(baseline_path)
    errors_map = raw.get("baseline_errors", {})
    if not isinstance(errors_map, dict):
        raise ValueError(
            "Invalid mypy_baseline.json: 'baseline_errors' must be a dict."
        )
    return {
        str(k).replace("\\", "/"): int(v) for k, v in errors_map.items() if int(v) > 0
    }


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
    for rel_path, actual_lines in sorted(errors_by_file.items()):
        if rel_path not in prod_set and rel_path.startswith(("research/", "desktop/")):
            if rel_path.startswith(("research/eval_sets/", "research/tests/")):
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
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    baseline_path = (
        args.baseline.resolve()
        if args.baseline is not None
        else repo_root / "tools" / "mypy_baseline.json"
    )

    try:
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
        baseline = load_baseline(baseline_path)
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
