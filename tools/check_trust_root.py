#!/usr/bin/env python3
"""
HUGUR AI (PAI) - Trust-Root Integrity, Hash-Parity, and PR Diff Guard.

Verifies cryptographic and governance invariants for the release trust root:
  1. research/trust.json parses cleanly and satisfies research/updater.py validation.
  2. research/trust.json contains at least one non-revoked, valid Ed25519 public key.
  3. constitution_sha256 in research/trust.json matches the live SHA-256 of docs/CONSTITUTION.md.
  4. In --pr-base-ref mode, fails closed when a pull request modifies protected trust-root
     or CI merge-gate governance files (such as docs/CONSTITUTION.md, research/trust.json,
     .github/CODEOWNERS, .github/workflows/, .github/rulesets/, tools/check_trust_root.py,
     or tools/ci_gate_runner.py) unless the 'trust-root-approved' pull request label is present.

Uses only Python 3.12 standard library modules and existing repository modules.
Prints a PASS / FAIL audit summary and exits with code 0 on pass or 1 on failure.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Sequence
from pathlib import Path

try:
    from tools.hash_utils import sha256_file
except ModuleNotFoundError:
    try:
        from hash_utils import sha256_file  # type: ignore[no-redef]
    except ModuleNotFoundError:
        _hash_utils_path = Path(__file__).resolve().parent / "hash_utils.py"
        if _hash_utils_path.is_file():
            _hash_utils_spec = importlib.util.spec_from_file_location(
                "tools.hash_utils", _hash_utils_path
            )
            if _hash_utils_spec is None or _hash_utils_spec.loader is None:
                raise
            _hash_utils_mod = importlib.util.module_from_spec(_hash_utils_spec)
            _hash_utils_spec.loader.exec_module(_hash_utils_mod)
            sha256_file = _hash_utils_mod.sha256_file
        else:
            # Standalone single-file base-ref extraction (e.g., git show <base>:tools/check_trust_root.py)
            def sha256_file(path: Path | str) -> str:
                with open(path, "rb") as f:
                    return hashlib.file_digest(f, "sha256").hexdigest().lower()


# Ensure UTF-8 console output on Windows runners
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parent.parent
pai_updater = None


@dataclasses.dataclass(frozen=True)
class CodeownersRule:
    line_number: int
    raw_pattern: str
    owners: tuple[str, ...]
    regex: re.Pattern[str]

    def matches(self, repo_rel_path: str) -> bool:
        return bool(self.regex.match(repo_rel_path))


def normalize_repo_path(path: str) -> str:
    """Normalizes a repository-relative path using forward slashes."""
    norm = path.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def _glob_to_regex_fragment(pattern: str) -> str:
    """Translates a gitignore/CODEOWNERS glob fragment into a regex string."""
    out: list[str] = []
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "*":
            if i + 1 < n and pattern[i + 1] == "*":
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
    """Compiles a GitHub CODEOWNERS pattern into a full-path regex."""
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
        full_re = f"{prefix}{body_re}(?:/.*)?$"

    return re.compile(full_re)


def _split_codeowners_line(line: str) -> list[str]:
    """Splits a CODEOWNERS rule line into [pattern, owner1, ...], respecting escaped spaces."""
    tokens: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\" and i + 1 < n and line[i + 1] == " ":
            buf.append(" ")
            i += 2
            continue
        if ch == "#" and (not buf):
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


def parse_codeowners(text: str) -> list[CodeownersRule]:
    """Parses `.github/CODEOWNERS` content into ordered rules (last match wins)."""
    rules: list[CodeownersRule] = []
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
) -> tuple[str, ...]:
    """Returns effective owners for repo_rel_path using last-match-wins semantics."""
    norm = normalize_repo_path(repo_rel_path)
    effective: tuple[str, ...] = ()
    for rule in rules:
        if rule.matches(norm):
            effective = rule.owners
    return effective


DEFAULT_TRUST_JSON = REPO_ROOT / "research" / "trust.json"
DEFAULT_CONSTITUTION = REPO_ROOT / "docs" / "CONSTITUTION.md"

CODEOWNERS_REL_PATH = ".github/CODEOWNERS"
FLOOR_MANIFEST_REL_PATH = "tools/ci_gate_floors.json"
REQUIRED_CODEOWNER = "@hirushasuhan"
REQUIRED_CODEOWNERS_PATHS: tuple[str, ...] = (
    "docs/CONSTITUTION.md",
    "research/trust.json",
    ".github/CODEOWNERS",
    ".github/workflows/",
    ".github/rulesets/",
    ".github/rulesets/master-ci-gate.json",
    ".github/scripts/",
    ".github/scripts/ai_pr_bot.py",
    "tools/check_trust_root.py",
    "tools/check_threat_model_sync.py",
    "tools/check_codeowners_parity.py",
    "tools/detect_desktop_ci_changes.py",
    "tools/check_ruleset_drift.py",
    "tools/check_subprocess_win32.py",
    "tools/check_import_boundaries.py",
    "tools/check_js_import_boundaries.py",
    "tools/check_mypy_ratchet.py",
    "tools/mypy_baseline.json",
    "tools/check_s110_ratchet.py",
    "tools/s110_baseline.json",
    "tools/check_test_sleep_ratchet.py",
    "tools/test_sleep_baseline.json",
    "tools/check_release_version.py",
    "tools/check_dead_css.py",
    "tools/check_playwright_waits.py",
    "tools/check_workflow_hygiene.py",
    "tools/hash_utils.py",
    "tools/release_manifest.py",
    "tools/finalize_signed_release.py",
    "tools/sign_exact_manifest.py",
    "tools/publish_release.py",
    "tools/make_catalog_input.py",
    "tools/fetch_push_pr_metadata.py",
    "desktop/asset_manifest.py",
    "desktop/scripts/validate_tauri_config.py",
    "desktop/scripts/validate_tauri_ipc.py",
    "desktop/scripts/validate_bridge_routes.py",
    "desktop/scripts/validate_csharp_helpers.py",
    "pyproject.toml",
    ".stylelintrc.json",
    "eslint.config.mjs",
    ".pre-commit-config.yaml",
    "tools/requirements-ruff.txt",
    "tools/requirements-mypy.txt",
    "research/requirements-ci.txt",
    "desktop/requirements-playwright.txt",
    "tools/stylelint/package.json",
    "tools/stylelint/package-lock.json",
    "tools/axe/package.json",
    "tools/axe/package-lock.json",
    "tools/eslint/package.json",
    "tools/eslint/package-lock.json",
)

# Threat-model docs (docs/TRUST_BOUNDARY_DIAGRAM.md, docs/STRIDE_THREAT_MODEL.md,
# docs/THREAT_MODEL.md) are intentionally excluded so normal feature PRs can update
# them per AGENTS.md:L7-L12 without requiring 'trust-root-approved'.
PROTECTED_TRUST_ROOT_FILES: tuple[str, ...] = (
    "docs/CONSTITUTION.md",
    "research/trust.json",
    "research/__init__.py",
    "research/updater.py",
    "research/updater_errors.py",
    "research/ed25519_ref.py",
    "research/atomic_io.py",
    "research/hash_utils.py",
    "desktop/asset_manifest.py",
    CODEOWNERS_REL_PATH,
    ".github/workflows/",
    ".github/rulesets/",
    ".github/rulesets/master-ci-gate.json",
    ".github/scripts/",
    ".github/scripts/ai_pr_bot.py",
    ".pre-commit-config.yaml",
    "tools/check_trust_root.py",
    "tools/check_threat_model_sync.py",
    "tools/check_codeowners_parity.py",
    "tools/check_unsafe_isolation.py",
    "tools/check_secrets.py",
    "tools/check_pins.py",
    "tools/check_n_plus_1.py",
    "tools/ci_gate_runner.py",
    "tools/detect_desktop_ci_changes.py",
    "tools/check_ruleset_drift.py",
    "tools/apply_ruleset.py",
    "tools/check_subprocess_win32.py",
    "tools/check_import_boundaries.py",
    "tools/check_js_import_boundaries.py",
    "tools/check_mypy_ratchet.py",
    "tools/mypy_baseline.json",
    "tools/check_s110_ratchet.py",
    "tools/s110_baseline.json",
    "tools/check_test_sleep_ratchet.py",
    "tools/test_sleep_baseline.json",
    "tools/check_release_version.py",
    "tools/check_dead_css.py",
    "tools/check_playwright_waits.py",
    "tools/check_workflow_hygiene.py",
    "tools/hash_utils.py",
    "tools/release_manifest.py",
    "tools/finalize_signed_release.py",
    "tools/sign_exact_manifest.py",
    "tools/publish_release.py",
    "tools/make_catalog_input.py",
    "tools/playwright_test_helper.py",
    "tools/windows_parity_run.py",
    "tools/fetch_push_pr_metadata.py",
    "tools/requirements-ruff.txt",
    "tools/requirements-mypy.txt",
    "research/requirements-ci.txt",
    "desktop/requirements-playwright.txt",
    "tools/stylelint/package.json",
    "tools/stylelint/package-lock.json",
    "tools/axe/package.json",
    "tools/axe/package-lock.json",
    "tools/eslint/package.json",
    "tools/eslint/package-lock.json",
    "desktop/scripts/validate_tauri_config.py",
    "desktop/scripts/validate_tauri_ipc.py",
    "desktop/scripts/validate_bridge_routes.py",
    "desktop/scripts/validate_csharp_helpers.py",
    "pyproject.toml",
    ".stylelintrc.json",
    "eslint.config.mjs",
)
REQUIRED_APPROVAL_LABEL = "trust-root-approved"
VERIFY_SUBPROCESS_TIMEOUT_SECONDS = 60.0
_VERIFY_REQUIRED_PASS_MARKERS: tuple[str, ...] = (
    "1. TRUST.JSON PARSE & ED25519 KEY VALIDATION: PASS",
    "2. CONSTITUTION SHA-256 PARITY: PASS",
    "TRUST-ROOT AUDIT VERDICT: PASS",
)


def _load_updater_module(repo_root: Path = REPO_ROOT):
    """Loads research/updater.py, supporting standalone execution via --repo-root."""
    global pai_updater
    if pai_updater is not None:
        return pai_updater
    resolved_root = Path(repo_root).resolve()
    research_dir = resolved_root / "research"
    for candidate in (str(resolved_root), str(research_dir)):
        if Path(candidate).is_dir() and candidate not in sys.path:
            sys.path.insert(0, candidate)
    import updater as loaded_updater

    pai_updater = loaded_updater
    return pai_updater


def verify_trust_root(
    trust_json_path: Path = DEFAULT_TRUST_JSON,
    constitution_path: Path = DEFAULT_CONSTITUTION,
    repo_root: Path = REPO_ROOT,
) -> tuple[bool, list[str]]:
    """
    Validates trust.json via research/updater.py, ensures at least one non-revoked
    valid Ed25519 key is present, and verifies live SHA-256 parity with CONSTITUTION.md.

    Returns (passed, report_lines).
    """
    lines: list[str] = []
    all_ok = True

    lines.append("=" * 80)
    lines.append("HUGUR AI TRUST-ROOT INTEGRITY & CONSTITUTION HASH-PARITY AUDIT")
    lines.append("=" * 80)

    trust_path = Path(trust_json_path)
    const_path = Path(constitution_path)

    # 1. Trust JSON parsing & Ed25519 key validation via research/updater.py
    updater_instance = None
    trust_error: str | None = None
    if not trust_path.is_file():
        trust_error = f"trust.json not found at: {trust_path}"
    else:
        try:
            updater_mod = _load_updater_module(repo_root)
            with tempfile.TemporaryDirectory(prefix="hugur-trust-check-") as tmp_dir:
                tmp_trust_dir = Path(tmp_dir) / "trust"
                tmp_install_dir = Path(tmp_dir) / "install"
                tmp_trust_dir.mkdir(parents=True, exist_ok=True)
                tmp_install_dir.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(trust_path, tmp_trust_dir / "trust.json")
                updater_instance = updater_mod.Updater(
                    trust_root=str(tmp_trust_dir),
                    install_root=str(tmp_install_dir),
                )
        except Exception as exc:
            trust_error = f"Updater trust validation failed: {exc}"

    if trust_error is not None or updater_instance is None:
        all_ok = False
        lines.append("1. TRUST.JSON PARSE & ED25519 KEY VALIDATION: FAIL")
        lines.append(f"   [FAIL    ] trust.json                    : {trust_error}")
        lines.append("")
        pinned_sha = None
        active_key_ids: list[str] = []
    else:
        active_key_ids = sorted(
            kid for kid in updater_instance.keys if isinstance(kid, str) and kid.strip()
        )
        pinned_sha = updater_instance.constitution_sha256.lower()
        keys_ok = len(active_key_ids) >= 1
        if not keys_ok:
            all_ok = False
            lines.append("1. TRUST.JSON PARSE & ED25519 KEY VALIDATION: FAIL")
            lines.append(
                "   [FAIL    ] active Ed25519 keys           : "
                "no non-revoked valid Ed25519 keys found in trust.json"
            )
        else:
            lines.append("1. TRUST.JSON PARSE & ED25519 KEY VALIDATION: PASS")
            lines.append(
                f"   [MATCH   ] active Ed25519 keys           : {', '.join(active_key_ids)}"
            )
        lines.append("")

    # 2. Live Constitution SHA-256 parity
    if not const_path.is_file():
        all_ok = False
        lines.append("2. CONSTITUTION SHA-256 PARITY: FAIL")
        lines.append(
            f"   [FAIL    ] docs/CONSTITUTION.md          : file not found at {const_path}"
        )
        lines.append(f"   [INFO    ] research/trust.json           : {pinned_sha}")
        lines.append("")
    else:
        live_sha = sha256_file(const_path)
        parity_ok = pinned_sha is not None and live_sha == pinned_sha
        if not parity_ok:
            all_ok = False
        lines.append(
            f"2. CONSTITUTION SHA-256 PARITY: {'PASS' if parity_ok else 'FAIL'}"
        )
        lines.append(
            f"   [{'MATCH' if parity_ok else 'MISMATCH':8}] docs/CONSTITUTION.md          : {live_sha}"
        )
        lines.append(
            f"   [{'MATCH' if parity_ok else 'MISMATCH':8}] research/trust.json           : {pinned_sha}"
        )
        lines.append("")

    lines.append("=" * 80)
    lines.append(f"TRUST-ROOT AUDIT VERDICT: {'PASS' if all_ok else 'FAIL'}")
    lines.append("=" * 80)

    return all_ok, lines


def _run_verify_trust_root_subprocess(
    trust_json_path: Path,
    constitution_path: Path,
    repo_root: Path,
    timeout_seconds: float = VERIFY_SUBPROCESS_TIMEOUT_SECONDS,
) -> tuple[bool, list[str]]:
    """
    Executes verify_trust_root() in an isolated child Python subprocess so PR-head
    modules (such as research/updater.py) cannot mutate the parent guard process's
    sys.path, module state, or environment variables.

    Fails closed if the subprocess exits non-zero, times out, fails to launch, or
    produces unexpected output lacking the expected PASS verdict markers.
    """
    script_path = Path(__file__).resolve()
    cmd = [
        sys.executable,
        "-I",
        str(script_path),
        "--repo-root",
        str(Path(repo_root).resolve()),
        "--trust-json",
        str(Path(trust_json_path).resolve()),
        "--constitution",
        str(Path(constitution_path).resolve()),
    ]
    child_env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("PR_LABELS", "GITHUB_EVENT_PATH", "PYTHONPATH", "PYTHONSTARTUP")
    }
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(script_path.parent),
            env=child_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, [
            "=" * 80,
            "HUGUR AI TRUST-ROOT INTEGRITY & CONSTITUTION HASH-PARITY AUDIT",
            "=" * 80,
            f"   [FAIL    ] isolated verification         : subprocess timed out after {timeout_seconds}s",
            "=" * 80,
            "TRUST-ROOT AUDIT VERDICT: FAIL",
            "=" * 80,
        ]
    except OSError as exc:
        return False, [
            "=" * 80,
            "HUGUR AI TRUST-ROOT INTEGRITY & CONSTITUTION HASH-PARITY AUDIT",
            "=" * 80,
            f"   [FAIL    ] isolated verification         : failed to spawn subprocess: {exc}",
            "=" * 80,
            "TRUST-ROOT AUDIT VERDICT: FAIL",
            "=" * 80,
        ]

    stdout_lines = proc.stdout.splitlines() if proc.stdout else []
    stderr_text = proc.stderr.strip() if proc.stderr else ""

    if proc.returncode != 0:
        lines = list(stdout_lines)
        if stderr_text:
            lines.append(f"   [FAIL    ] isolated verification stderr  : {stderr_text}")
        if not lines:
            lines = [
                f"   [FAIL    ] isolated verification         : subprocess exited with code {proc.returncode}"
            ]
        return False, lines

    stdout_text = proc.stdout or ""
    has_expected_markers = (
        all(marker in stdout_text for marker in _VERIFY_REQUIRED_PASS_MARKERS)
        and "TRUST-ROOT AUDIT VERDICT: FAIL" not in stdout_text
    )
    if not has_expected_markers:
        lines = list(stdout_lines)
        if stderr_text:
            lines.append(f"   [FAIL    ] isolated verification stderr  : {stderr_text}")
        lines.append(
            "   [FAIL    ] isolated verification         : "
            "subprocess exited 0 with unexpected output (missing PASS audit markers; failing closed)"
        )
        return False, lines

    return True, stdout_lines


def get_pr_changed_files(base_ref: str, repo_root: Path = REPO_ROOT) -> list[str]:
    """Returns normalized file paths modified between base_ref...HEAD (fail-closed on git error)."""
    if not base_ref or not base_ref.strip():
        raise RuntimeError("PR base ref must be a non-empty git reference.")
    cmd = ["git", "diff", "--name-only", "--no-renames", f"{base_ref}...HEAD"]
    proc = subprocess.run(
        cmd,
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or f"exit code {proc.returncode}"
        raise RuntimeError(
            f"Failed to compute git diff against '{base_ref}' (failing closed): {stderr}"
        )
    changed = []
    for line in proc.stdout.splitlines():
        norm = normalize_repo_path(line)
        if norm:
            changed.append(norm)
    return changed


def file_exists_in_git_ref(
    git_ref: str,
    repo_rel_path: str,
    repo_root: Path = REPO_ROOT,
) -> bool:
    """Returns True if repo_rel_path exists in git_ref (fails closed on git error)."""
    if not git_ref or not git_ref.strip():
        raise RuntimeError("Git reference must be non-empty.")
    norm_path = normalize_repo_path(repo_rel_path)
    cmd = ["git", "ls-tree", "--name-only", git_ref, "--", norm_path]
    proc = subprocess.run(
        cmd,
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or f"exit code {proc.returncode}"
        raise RuntimeError(
            f"Failed to inspect '{norm_path}' at git ref '{git_ref}' (failing closed): {stderr}"
        )
    return bool(proc.stdout.strip())


def verify_codeowners_rules(
    codeowners_path: Path = REPO_ROOT / CODEOWNERS_REL_PATH,
    required_paths: Sequence[str] = REQUIRED_CODEOWNERS_PATHS,
    required_owner: str = REQUIRED_CODEOWNER,
) -> tuple[bool, list[str]]:
    """Verifies that CODEOWNERS assigns required_owner to all required trust-root paths."""
    errors: list[str] = []
    path = Path(codeowners_path)
    if not path.is_file():
        return False, [f"CODEOWNERS file not found at {path}"]

    rules = parse_codeowners(path.read_text(encoding="utf-8"))

    for req in required_paths:
        norm_req = normalize_repo_path(req)
        probe_path = (
            f"{norm_req.rstrip('/')}/__codeowners_probe__"
            if norm_req.endswith("/")
            else norm_req
        )
        owners = resolve_owners(rules, probe_path)
        if required_owner not in owners:
            errors.append(
                f"Missing CODEOWNERS rule assigning {required_owner} to {norm_req}"
            )

    return len(errors) == 0, errors


def parse_pr_labels(
    pr_labels_arg: str | None = None,
    env: dict | None = None,
) -> set[str]:
    """
    Resolves pull request labels from CLI --pr-labels, PR_LABELS env var, or GITHUB_EVENT_PATH.
    """
    env_map = os.environ if env is None else env

    raw_labels: str | None = pr_labels_arg
    if raw_labels is None and "PR_LABELS" in env_map:
        raw_labels = env_map.get("PR_LABELS", "")

    if raw_labels is not None:
        return {part.strip() for part in raw_labels.split(",") if part.strip()}

    event_path = env_map.get("GITHUB_EVENT_PATH")
    if event_path:
        try:
            with open(event_path, encoding="utf-8") as f:
                event = json.load(f)
            labels_obj = event.get("pull_request", {}).get("labels", [])
            if isinstance(labels_obj, list):
                return {
                    str(item.get("name", "")).strip()
                    for item in labels_obj
                    if isinstance(item, dict) and str(item.get("name", "")).strip()
                }
        except Exception:
            # Fail closed: treat unreadable/malformed event payload as no approval labels
            return set()

    return set()


def _matches_protected_path(
    norm_path: str,
    protected_exact: set[str],
    protected_prefixes: tuple[str, ...],
) -> bool:
    if not norm_path:
        return False
    if norm_path in protected_exact:
        return True
    return any(norm_path.startswith(prefix) for prefix in protected_prefixes)


def parse_floor_manifest_json(
    raw_text: str,
    *,
    source: str = FLOOR_MANIFEST_REL_PATH,
) -> dict[str, dict[str, int]]:
    """Parses and validates a tools/ci_gate_floors.json payload (fail-closed)."""
    raw = json.loads(raw_text)
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid {source}: top-level JSON must be an object.")
    floors_obj = raw.get("floors")
    if not isinstance(floors_obj, dict) or not floors_obj:
        raise ValueError(f"Invalid {source}: missing non-empty 'floors' mapping.")
    parsed: dict[str, dict[str, int]] = {}
    for mode, platform_map in floors_obj.items():
        if not isinstance(mode, str) or not mode.strip():
            raise ValueError(f"Invalid {source}: mode key must be a non-empty string.")
        if not isinstance(platform_map, dict) or not platform_map:
            raise ValueError(
                f"Invalid {source}: mode {mode!r} must map platforms to positive ints."
            )
        parsed_platforms: dict[str, int] = {}
        for plat, count in platform_map.items():
            if not isinstance(plat, str) or not plat.strip():
                raise ValueError(
                    f"Invalid {source}: platform key in {mode!r} must be a non-empty string."
                )
            if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
                raise ValueError(
                    f"Invalid {source}: floor for {mode!r}[{plat!r}] must be a positive integer, got {count!r}."
                )
            parsed_platforms[plat] = count
        parsed[mode] = parsed_platforms
    return parsed


def load_floor_manifest_from_git_ref(
    git_ref: str,
    manifest_rel_path: str = FLOOR_MANIFEST_REL_PATH,
    repo_root: Path = REPO_ROOT,
) -> dict[str, dict[str, int]]:
    """Loads tools/ci_gate_floors.json from a git reference (fails closed on git/JSON error)."""
    if not git_ref or not git_ref.strip():
        raise RuntimeError("Git reference must be non-empty.")
    norm_path = normalize_repo_path(manifest_rel_path)
    proc = subprocess.run(
        ["git", "show", f"{git_ref.strip()}:{norm_path}"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or f"exit code {proc.returncode}"
        raise RuntimeError(
            f"Failed to read '{norm_path}' at git ref '{git_ref}' (failing closed): {stderr}"
        )
    return parse_floor_manifest_json(
        proc.stdout,
        source=f"{git_ref.strip()}:{norm_path}",
    )


def check_floor_manifest_monotonicity(
    base_ref: str,
    repo_root: Path = REPO_ROOT,
    manifest_rel_path: str = FLOOR_MANIFEST_REL_PATH,
) -> tuple[bool, list[str]]:
    """Verifies that tools/ci_gate_floors.json only makes monotonic upward floor updates.

    Lowering any floor, removing a mode or platform, deleting the file, or writing
    malformed JSON returns (False, violations) so the PR diff guard fails closed
    unless 'trust-root-approved' is present.
    """
    norm_path = normalize_repo_path(manifest_rel_path)
    head_path = repo_root / norm_path
    if not head_path.is_file():
        return False, [f"{norm_path} was deleted"]
    try:
        head_floors = parse_floor_manifest_json(
            head_path.read_text(encoding="utf-8"),
            source=norm_path,
        )
    except Exception as exc:
        return False, [f"Invalid {norm_path}: {exc}"]

    if not file_exists_in_git_ref(base_ref, norm_path, repo_root=repo_root):
        return True, []

    base_floors = load_floor_manifest_from_git_ref(
        base_ref,
        manifest_rel_path=norm_path,
        repo_root=repo_root,
    )
    violations: list[str] = []
    for mode, base_platforms in sorted(base_floors.items()):
        head_platforms = head_floors.get(mode)
        if head_platforms is None:
            violations.append(f"mode {mode!r} removed from {norm_path}")
            continue
        for plat, base_floor in sorted(base_platforms.items()):
            if plat not in head_platforms:
                violations.append(
                    f"platform {plat!r} removed from {mode!r} in {norm_path}"
                )
                continue
            head_floor = head_platforms[plat]
            if head_floor < base_floor:
                violations.append(
                    f"floor for {mode!r}[{plat!r}] decreased from {base_floor} to {head_floor}"
                )
    return len(violations) == 0, violations


def check_pr_diff_guard(
    changed_files: Iterable[str],
    pr_labels: Iterable[str],
    protected_files: Sequence[str] = PROTECTED_TRUST_ROOT_FILES,
    required_label: str = REQUIRED_APPROVAL_LABEL,
    bootstrap_allowed_files: Iterable[str] = (),
    floor_manifest_violations: Sequence[str] = (),
) -> tuple[bool, list[str]]:
    """
    Fails closed if any protected trust-root or CI merge-gate file was modified
    without the required PR label, or if tools/ci_gate_floors.json lowered or
    removed any floor without the required PR label. Entries in protected_files
    ending with '/' match any file under that directory prefix.
    Files in bootstrap_allowed_files (e.g. initial creation of a verified .github/CODEOWNERS
    that did not exist in the PR base ref) are exempt from the label requirement.
    """
    normalized_changed = [
        normalize_repo_path(path) for path in changed_files if normalize_repo_path(path)
    ]
    normalized_protected = [
        normalize_repo_path(p) for p in protected_files if normalize_repo_path(p)
    ]
    protected_prefixes = tuple(p for p in normalized_protected if p.endswith("/"))
    protected_exact = {p for p in normalized_protected if not p.endswith("/")}
    bootstrap_set = {normalize_repo_path(p) for p in bootstrap_allowed_files}
    all_protected_touched = sorted(
        {
            path
            for path in normalized_changed
            if _matches_protected_path(
                path,
                protected_exact,
                protected_prefixes,
            )
        }
    )
    bootstrapped = [p for p in all_protected_touched if p in bootstrap_set]
    touched = [p for p in all_protected_touched if p not in bootstrap_set]
    floor_violations = [v.strip() for v in floor_manifest_violations if v and v.strip()]
    if floor_violations and FLOOR_MANIFEST_REL_PATH not in touched:
        touched = sorted({*touched, FLOOR_MANIFEST_REL_PATH})
    floor_manifest_monotonic_ok = (
        FLOOR_MANIFEST_REL_PATH in normalized_changed and not floor_violations
    )
    label_set = {label.strip() for label in pr_labels if label and label.strip()}

    lines: list[str] = []
    lines.append("=" * 80)
    lines.append("HUGUR AI PULL REQUEST TRUST-ROOT DIFF GUARD")
    lines.append("=" * 80)

    if not touched:
        lines.append("PR DIFF GUARD: PASS")
        if bootstrapped:
            lines.append(
                f"   [PASS    ] bootstrapped governance files : {', '.join(bootstrapped)} "
                "(initial creation verified)"
            )
        if floor_manifest_monotonic_ok:
            lines.append(
                f"   [PASS    ] floor manifest ratchet      : {FLOOR_MANIFEST_REL_PATH} "
                "(monotonic floor update verified)"
            )
        if not bootstrapped and not floor_manifest_monotonic_ok:
            lines.append(
                "   [PASS    ] protected trust-root files    : no protected files modified"
            )
        lines.append("=" * 80)
        return True, lines

    if required_label in label_set:
        lines.append("PR DIFF GUARD: PASS")
        lines.append(
            f"   [PASS    ] protected files modified      : {', '.join(touched)}"
        )
        if floor_violations:
            lines.append(
                "   [PASS    ] floor manifest ratchet      : "
                + "; ".join(floor_violations)
            )
        lines.append(
            f"   [PASS    ] authorization label           : '{required_label}' present"
        )
        lines.append("=" * 80)
        return True, lines

    lines.append("PR DIFF GUARD: FAIL")
    lines.append(f"   [FAIL    ] protected files modified      : {', '.join(touched)}")
    if floor_violations:
        lines.append(
            "   [FAIL    ] floor manifest ratchet      : " + "; ".join(floor_violations)
        )
    lines.append(
        f"   [FAIL    ] authorization label           : missing required '{required_label}' label"
    )
    lines.append("")
    lines.append(
        "POLICY VIOLATION (AGENTS.md lines 51-52): Trust-root and CI merge-gate governance "
        "paths (docs/CONSTITUTION.md, research/trust.json, .github/CODEOWNERS, "
        ".github/workflows/, .github/rulesets/, tools/check_trust_root.py, "
        "tools/ci_gate_runner.py, lowering/removing floors in tools/ci_gate_floors.json, "
        "and CI gate scripts) must not be modified without "
        "explicit owner authorization (@hirushasuhan)."
    )
    lines.append(
        f"After owner review and hash-parity verification, a maintainer must apply the "
        f"'{required_label}' label to this pull request before merge."
    )
    lines.append("=" * 80)
    return False, lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Verify research/trust.json validity, active Ed25519 keys, live SHA-256 parity "
            "with docs/CONSTITUTION.md, and optional pull request trust-root diff authorization."
        )
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help=(
            "Repository root directory used to resolve default trust.json, "
            "CONSTITUTION.md, .github/CODEOWNERS, and git diff "
            "(default: parent of tools/)."
        ),
    )
    parser.add_argument(
        "--trust-json",
        type=Path,
        default=None,
        help="Path to trust.json (default: <repo-root>/research/trust.json)",
    )
    parser.add_argument(
        "--constitution",
        type=Path,
        default=None,
        help="Path to CONSTITUTION.md (default: <repo-root>/docs/CONSTITUTION.md)",
    )
    parser.add_argument(
        "--pr-base-ref",
        default=None,
        help=(
            "Git base reference for pull request diff guard (e.g. origin/master or base SHA). "
            "Fails closed if protected trust-root files changed without 'trust-root-approved' label."
        ),
    )
    parser.add_argument(
        "--pr-labels",
        default=None,
        help=(
            "Comma-separated pull request labels (falls back to PR_LABELS env var or "
            "GITHUB_EVENT_PATH when omitted)."
        ),
    )
    args = parser.parse_args(argv)

    all_passed = True
    try:
        repo_root = (
            args.repo_root.resolve() if args.repo_root is not None else REPO_ROOT
        )
        if not repo_root.is_dir():
            raise RuntimeError(f"Repository root directory does not exist: {repo_root}")

        trust_json_path = (
            args.trust_json
            if args.trust_json is not None
            else repo_root / "research" / "trust.json"
        )
        constitution_path = (
            args.constitution
            if args.constitution is not None
            else repo_root / "docs" / "CONSTITUTION.md"
        )

        if args.pr_base_ref is not None:
            # Run stdlib-only PR diff guard BEFORE loading any PR-head Python module.
            changed_files = get_pr_changed_files(args.pr_base_ref, repo_root=repo_root)
            labels = parse_pr_labels(pr_labels_arg=args.pr_labels)
            bootstrap_allowed: list[str] = []
            if CODEOWNERS_REL_PATH in changed_files:
                existed_in_base = file_exists_in_git_ref(
                    args.pr_base_ref,
                    CODEOWNERS_REL_PATH,
                    repo_root=repo_root,
                )
                if not existed_in_base:
                    codeowners_ok, _ = verify_codeowners_rules(
                        repo_root / CODEOWNERS_REL_PATH
                    )
                    if codeowners_ok:
                        bootstrap_allowed.append(CODEOWNERS_REL_PATH)
            floor_violations: list[str] = []
            if FLOOR_MANIFEST_REL_PATH in changed_files:
                _, floor_violations = check_floor_manifest_monotonicity(
                    args.pr_base_ref,
                    repo_root=repo_root,
                )
            diff_ok, diff_lines = check_pr_diff_guard(
                changed_files,
                labels,
                bootstrap_allowed_files=bootstrap_allowed,
                floor_manifest_violations=floor_violations,
            )
            print("\n".join(diff_lines))
            if not diff_ok:
                return 1

            # Isolate PR-head research/updater.py verification in a child subprocess.
            trust_ok, trust_lines = _run_verify_trust_root_subprocess(
                trust_json_path=trust_json_path,
                constitution_path=constitution_path,
                repo_root=repo_root,
            )
            print("\n".join(trust_lines))
            if not trust_ok:
                all_passed = False
        else:
            trust_ok, trust_lines = verify_trust_root(
                trust_json_path=trust_json_path,
                constitution_path=constitution_path,
                repo_root=repo_root,
            )
            print("\n".join(trust_lines))
            if not trust_ok:
                all_passed = False

        return 0 if all_passed else 1
    except Exception as exc:
        print(f"ERROR: Trust-root check failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
