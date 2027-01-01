#!/usr/bin/env python3
"""Ruff S110/S112 silent-exception baseline ratchet gate for research/ modules.

Enforces two invariants:
  1. All clean and newly hardened production modules under ``research/`` (any module
     absent from ``tools/s110_baseline.json``) must report strictly 0 ``S110``
     (try-except-pass) and ``S112`` (try-except-continue) violations.
  2. Legacy modules listed in ``tools/s110_baseline.json`` may not exceed their
     committed baseline violation count.

Frozen evaluation datasets under ``research/eval_sets/`` and test files under
``research/tests/`` are excluded so SHA-256 dataset pins remain intact.

When legacy violations are remediated, run:
    python tools/check_s110_ratchet.py --update-baseline
to lock in the lower counts (and automatically promote 0-violation files to strict checking).
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASELINE_PATH = REPO_ROOT / "tools" / "s110_baseline.json"
RESEARCH_ROOT = "research"
ENFORCED_RULES: tuple[str, ...] = ("S110", "S112")
PINNED_RUFF_VERSION = "0.17.8"


def discover_research_files(repo_root: Path = REPO_ROOT) -> list[str]:
    """Return sorted POSIX-relative paths of production Python modules under research/."""
    root_dir = repo_root / RESEARCH_ROOT
    if not root_dir.is_dir():
        return []
    files: list[str] = []
    for path in sorted(root_dir.rglob("*.py")):
        rel = path.relative_to(repo_root).as_posix()
        parts = path.relative_to(repo_root).parts
        if "__pycache__" in parts:
            continue
        if rel.startswith("research/eval_sets/") or rel.startswith("research/tests/"):
            continue
        if path.name.startswith("test_") or "tests" in parts:
            continue
        if any(
            seg in parts for seg in ("node_modules", "target", "dist", "build", ".venv")
        ):
            continue
        files.append(rel)
    return sorted(files)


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


def load_baseline(baseline_path: Path = DEFAULT_BASELINE_PATH) -> dict[str, int]:
    """Load committed per-file S110/S112 baseline counts."""
    if not baseline_path.is_file():
        raise FileNotFoundError(f"S110/S112 baseline file not found: {baseline_path}")
    raw = json.loads(baseline_path.read_text(encoding="utf-8"))
    counts_map = raw.get("baseline_violations", {})
    if not isinstance(counts_map, dict):
        raise ValueError(
            "Invalid s110_baseline.json: 'baseline_violations' must be a dict."
        )
    return {
        str(k).replace("\\", "/"): int(v) for k, v in counts_map.items() if int(v) > 0
    }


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
        "research_file_count": len(research_files),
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


def evaluate_ratchet(
    research_files: list[str],
    violations_by_file: dict[str, list[str]],
    baseline: dict[str, int],
) -> tuple[bool, list[str]]:
    """Compare live S110/S112 violations against committed baseline counts."""
    prod_set = set(research_files)
    regressions: list[tuple[str, int, int, list[str]]] = []
    improvements: list[tuple[str, int, int]] = []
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

    for rel_path, actual_lines in sorted(violations_by_file.items()):
        if rel_path not in prod_set and rel_path.startswith("research/"):
            if rel_path.startswith(("research/eval_sets/", "research/tests/")):
                continue
            if actual_lines:
                expected_max = baseline.get(rel_path, 0)
                if len(actual_lines) > expected_max:
                    regressions.append(
                        (rel_path, expected_max, len(actual_lines), actual_lines)
                    )

    lines: list[str] = [
        "=" * 80,
        f"RUFF S110/S112 SILENT-EXCEPTION RATCHET GATE (ruff=={PINNED_RUFF_VERSION})",
        "=" * 80,
        f"Research modules checked     : {len(research_files)}",
        f"Strict 0-violation clean     : {clean_count}",
        f"Total legacy S110/S112 count : {total_actual} (baseline cap: {sum(baseline.values())})",
    ]

    if improvements:
        lines.append("")
        lines.append(
            f"IMPROVEMENTS ({len(improvements)} file(s) reduced S110/S112 violations; "
            "run `python tools/check_s110_ratchet.py --update-baseline` to lock in):"
        )
        for rel_path, old_cnt, new_cnt in improvements:
            promo = " [PROMOTED TO STRICT 0-VIOLATION]" if new_cnt == 0 else ""
            lines.append(f"  - {rel_path}: {old_cnt} -> {new_cnt}{promo}")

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
        lines.append("=" * 80)
        lines.append("S110/S112 RATCHET VERDICT: FAIL")
        lines.append("=" * 80)
        return False, lines

    lines.append("=" * 80)
    lines.append("S110/S112 RATCHET VERDICT: PASS")
    lines.append("=" * 80)
    return True, lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Enforce zero Ruff S110/S112 violations on clean/hardened research/ modules "
            "and a non-increasing baseline ratchet on legacy research/ modules."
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
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    baseline_path = (
        args.baseline.resolve()
        if args.baseline is not None
        else repo_root / "tools" / "s110_baseline.json"
    )

    try:
        research_files = discover_research_files(repo_root)
        if not research_files:
            print(
                "ERROR: No production research/ Python files discovered.",
                file=sys.stderr,
            )
            return 1

        rc, stdout, stderr = run_ruff_s110(research_files, repo_root=repo_root)
        # Ruff returns 0 (no violations), 1 (violations found), or 2 (fatal/config error).
        if rc not in (0, 1):
            print(
                f"ERROR: ruff exited with fatal code {rc}:\n{stderr}\n{stdout}",
                file=sys.stderr,
            )
            return 1

        violations_by_file = parse_ruff_json(stdout, repo_root=repo_root)

        if args.update_baseline:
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
        passed, report_lines = evaluate_ratchet(
            research_files, violations_by_file, baseline
        )
        print("\n".join(report_lines))
        return 0 if passed else 1
    except Exception as exc:
        print(f"ERROR: S110/S112 ratchet check failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
