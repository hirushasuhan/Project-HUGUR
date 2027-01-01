#!/usr/bin/env python3
"""Fail-closed CODEOWNERS Security-Boundary Parity Gate for HUGUR AI (PAI).

Parses `.github/CODEOWNERS` using GitHub CODEOWNERS / gitignore-style
last-match-wins semantics and verifies that:
  1. Every tracked file in the 7 core security-boundary domains has an
     effective owner (`@hirushasuhan`).
  2. Every tracked file matched by `TRIGGER_RULES` in
     `tools/check_threat_model_sync.py` has an effective owner (`@hirushasuhan`).
  3. All required trust-root and merge-gate governance files (derived from
     `tools/check_trust_root.py`) have effective ownership.
  4. Every non-comment rule in `.github/CODEOWNERS` matches at least one
     tracked file (rejects stale or nonexistent paths such as
     `desktop/src-tauri/capabilities/`).
  5. Every non-exempt local gate script and lint configuration invoked by
     `.github/workflows/*.yml` is registered in `PROTECTED_TRUST_ROOT_FILES`
     in `tools/check_trust_root.py` (fail-closed workflow-to-guard parity).
  6. The `check-trust-root` hook `files:` regex in `.pre-commit-config.yaml`
     matches every entry in `PROTECTED_TRUST_ROOT_FILES` in
     `tools/check_trust_root.py` (fail-closed pre-commit trust-root parity).
  7. Every tracked file in `_CORE_SECURITY_BOUNDARY_DOMAINS_1_TO_6` (Domains
     1-6) matches at least one category in `TRIGGER_RULES` in
     `tools/check_threat_model_sync.py` (fail-closed reverse-parity invariant).

Uses Python 3.12 standard library modules and existing repository modules only.
Exits 0 on full parity and 1 on any coverage gap, dead rule, or error.
"""

from __future__ import annotations

import argparse
import dataclasses
import fnmatch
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

from tools import check_trust_root  # noqa: E402

CodeownersRule = check_trust_root.CodeownersRule
normalize_repo_path = check_trust_root.normalize_repo_path
compile_codeowners_pattern = check_trust_root.compile_codeowners_pattern
parse_codeowners = check_trust_root.parse_codeowners
resolve_owners = check_trust_root.resolve_owners

REQUIRED_OWNER = "@hirushasuhan"
DEFAULT_CODEOWNERS_REL = ".github/CODEOWNERS"
DEFAULT_WORKFLOWS_REL = ".github/workflows"
DEFAULT_PRE_COMMIT_REL = ".pre-commit-config.yaml"
PRE_COMMIT_TRUST_ROOT_HOOK_ID = "check-trust-root"

# Explicit allowlist for non-gate scripts invoked in `.github/workflows/*.yml`.
# Unit test runners under tools/test_* are test suites rather than merge-gate scripts.
WORKFLOW_GATE_EXEMPT_GLOBS: Tuple[str, ...] = (
    "tools/test_*.py",
    "tools/test_*.js",
    "tools/test_*.mjs",
    "tools/test_*.cjs",
)

# Documented non-gate workflow scripts under tools/ or desktop/scripts/.
# Adding a new CI gate script must register it in PROTECTED_TRUST_ROOT_FILES
# (tools/check_trust_root.py) and .github/CODEOWNERS rather than exempting it here.
WORKFLOW_GATE_EXEMPT_SCRIPTS: Dict[str, str] = {
    "tools/windows_parity_run.py": (
        "Windows real-tree parity regression test runner (not a trust-root governance gate)."
    ),
    "tools/package_release.py": (
        "Release artifact packager invoked in release.yml (owned in Domain 2 CODEOWNERS)."
    ),
    "tools/verify_release_archive.py": (
        "Post-packaging release archive verifier invoked in release.yml (owned in Domain 2 CODEOWNERS)."
    ),
    "tools/stitch_pr_review_sync.py": (
        "Scheduled Stitch PR review snapshot sync utility in stitch-pr-review-sync.yml."
    ),
}

# Verified core security-boundary files across Domains 1-6.
_CORE_SECURITY_BOUNDARY_DOMAINS_1_TO_6: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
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
            "research/mcp_stdio_server.py",
            "core/src/verify_loop.rs",
            "core/src/verify_loop/codec.rs",
            "core/src/verify_loop/crypto_float.rs",
            "core/src/verify_loop/examples.rs",
            "core/src/verify_loop/policy.rs",
            "core/src/verify_loop/py_lexer.rs",
            "core/src/verify_loop/py_parser.rs",
            "core/src/verify_loop/strict_json.rs",
            "core/src/verify_loop/verdict.rs",
            "core/src/win32.rs",
        ),
    ),
    (
        "Ed25519 verification and updater",
        (
            "research/ed25519_ref.py",
            "research/updater.py",
            "research/sign_release.py",
            "research/pai_setup.py",
            "research/trust.json",
            "desktop/apply_pending_update.py",
            "desktop/asset_manifest.py",
            "core/src/ed25519.rs",
            "core/src/updater.rs",
            "core/src/bin/pai_launcher.rs",
            "packaging/build_launcher.py",
            "tools/sign_catalog.py",
            "tools/verify_release_archive.py",
            "tools/package_release.py",
            "tools/finalize_signed_release.py",
            "tools/sign_exact_manifest.py",
            "tools/publish_release.py",
            "tools/make_catalog_input.py",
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
            "research/safe_xml.py",
            "research/local_rag.py",
            "core/src/url_policy.rs",
            "core/src/ingest.rs",
            "core/src/ingest/limits.rs",
            "core/src/ingest/sanitize.rs",
            "core/src/ingest/secret_scan.rs",
            "core/src/ingest/walker.rs",
            "core/src/ingest/win_hazards.rs",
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
            "research/model_hub.py",
            "research/service_manager.py",
            "research/linux_binary_resolver.py",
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
            "desktop/bridge/__init__.py",
            "desktop/bridge/auth.py",
            "desktop/bridge/router.py",
            "desktop/bridge/handler.py",
            "desktop/bridge/routes/static.py",
            "desktop/workspace_guard.py",
            "desktop/desktop_launcher.py",
            "desktop/attachment_vault.py",
            "desktop/linux_portal.py",
            "desktop/platform_ops.py",
            "desktop/ui/index.html",
            "desktop/ui/csp_sanitizer.js",
            "desktop/ui/modules/main.js",
            "desktop/ui/modules/compat/globals.js",
            "desktop/src-tauri/tauri.conf.json",
            "desktop/src-tauri/gen/schemas/capabilities.json",
            "desktop/src-tauri/src/main.rs",
            "desktop/src-tauri/src/bridge.rs",
            "desktop/src-tauri/src/ipc_commands.rs",
            "desktop/src-tauri/src/platform_win32.rs",
            "desktop/src-tauri/src/release_slots.rs",
            "desktop/src-tauri/src/webview_permissions.rs",
            "desktop/src-tauri/Cargo.toml",
            "desktop/src-tauri/build.rs",
            "desktop/scripts/validate_tauri_config.py",
            "research/ephemeral_policy.py",
        ),
    ),
)


def _dedupe_paths(paths: Iterable[str]) -> Tuple[str, ...]:
    seen: set[str] = set()
    ordered: List[str] = []
    for raw in paths:
        norm = raw.strip().replace("\\", "/")
        while norm.startswith("./"):
            norm = norm[2:]
        norm = norm.lstrip("/")
        if norm and norm not in seen:
            seen.add(norm)
            ordered.append(norm)
    return tuple(ordered)


# Derived directly from tools/check_trust_root.py so merge-gate governance
# paths cannot drift between trust-root-guard and codeowners-parity.
REQUIRED_GOVERNANCE_PATHS: Tuple[str, ...] = _dedupe_paths(
    (
        *check_trust_root.REQUIRED_CODEOWNERS_PATHS,
        *check_trust_root.PROTECTED_TRUST_ROOT_FILES,
    )
)

_DOMAINS_1_TO_6_FILES: set[str] = {
    path
    for _, domain_paths in _CORE_SECURITY_BOUNDARY_DOMAINS_1_TO_6
    for path in domain_paths
}

_DOMAIN_7_GOVERNANCE_FILES: Tuple[str, ...] = _dedupe_paths(
    (
        "docs/CONSTITUTION.md",
        "docs/TRUST_BOUNDARY_DIAGRAM.md",
        "docs/STRIDE_THREAT_MODEL.md",
        "docs/THREAT_MODEL.md",
        ".github/CODEOWNERS",
        ".github/workflows/windows-ci.yml",
        *(
            path
            for path in REQUIRED_GOVERNANCE_PATHS
            if not path.endswith("/") and path not in _DOMAINS_1_TO_6_FILES
        ),
    )
)

# Verified core security-boundary files across all 7 architectural domains.
CORE_SECURITY_BOUNDARY_DOMAINS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    *_CORE_SECURITY_BOUNDARY_DOMAINS_1_TO_6,
    (
        "Threat-model docs and merge-gate governance",
        _DOMAIN_7_GOVERNANCE_FILES,
    ),
)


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
    workflow_gates_total: int = 0
    workflow_gates_protected: int = 0
    unprotected_workflow_gates: Dict[str, List[str]] = dataclasses.field(
        default_factory=dict
    )
    pre_commit_trust_root_total: int = 0
    pre_commit_trust_root_matched: int = 0
    unmatched_pre_commit_trust_root: List[str] = dataclasses.field(default_factory=list)
    reverse_trigger_total: int = 0
    reverse_trigger_covered: int = 0
    uncovered_core_by_trigger: Dict[str, List[str]] = dataclasses.field(
        default_factory=dict
    )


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


_RUN_KEY_RE = re.compile(r"^(\s*(?:-\s+)?)run:\s*(.*)$")
_BLOCK_SCALAR_RE = re.compile(r"^[|>][+-]?\d*(?:\s+#.*)?$")
_LOCAL_GATE_SCRIPT_RE = re.compile(
    r"(?<![A-Za-z0-9_./\\-])(?:\.[/\\])?"
    r"((?:tools|desktop[/\\]scripts)[/\\][A-Za-z0-9_./\\-]+\.(?:py|js|mjs|cjs|sh|ps1))"
    r"(?![A-Za-z0-9_./\\-])"
)
_PYTHON_MODULE_TOOLS_RE = re.compile(
    r"\bpython(?:3(?:\.\d+)?)?\s+-m\s+(tools\.[A-Za-z0-9_]+)\b"
)
_RUFF_CMD_RE = re.compile(r"\bruff\s+(?:check|format)\b")
_STYLELINT_CMD_RE = re.compile(r"(?:^|[\s/\\])stylelint(?:\s|$)")
_ESLINT_CMD_RE = re.compile(r"(?:^|[\s/\\])eslint(?:\.js)?(?:\s|$)")
_CONFIG_FLAG_RE = re.compile(r"--config(?:=|\s+)['\"]?([^\s'\"]+)['\"]?")


def load_workflow_files(workflows_dir: Path) -> Dict[str, str]:
    """Load all `.yml` / `.yaml` workflow files from workflows_dir (fails closed if missing/empty)."""
    if not workflows_dir.is_dir():
        raise RuntimeError(
            f"Workflows directory not found (failing closed): {workflows_dir}"
        )
    paths = sorted(
        p
        for p in workflows_dir.iterdir()
        if p.is_file() and p.suffix.lower() in (".yml", ".yaml")
    )
    if not paths:
        raise RuntimeError(
            f"No workflow YAML files found in {workflows_dir} (failing closed)."
        )
    return {p.name: p.read_text(encoding="utf-8") for p in paths}


def extract_workflow_run_blocks(workflow_text: str) -> List[str]:
    """Extract single-line and multi-line `run:` command blocks from a GitHub Actions YAML file."""
    blocks: List[str] = []
    lines = workflow_text.splitlines()
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        match = _RUN_KEY_RE.match(line)
        if not match:
            i += 1
            continue
        run_col = len(match.group(1))
        rhs = match.group(2).strip()
        if _BLOCK_SCALAR_RE.match(rhs):
            block_lines: List[str] = []
            i += 1
            while i < n:
                next_line = lines[i]
                if not next_line.strip():
                    block_lines.append("")
                    i += 1
                    continue
                next_indent = len(next_line) - len(next_line.lstrip(" "))
                if next_indent <= run_col:
                    break
                block_lines.append(next_line)
                i += 1
            blocks.append("\n".join(block_lines))
        else:
            if (rhs.startswith("'") and rhs.endswith("'") and len(rhs) >= 2) or (
                rhs.startswith('"') and rhs.endswith('"') and len(rhs) >= 2
            ):
                rhs = rhs[1:-1]
            blocks.append(rhs)
            i += 1
    return blocks


def extract_workflow_gate_references(workflow_text: str) -> set[str]:
    """Extract invoked local gate scripts and lint config files from workflow `run:` blocks."""
    refs: set[str] = set()
    for block in extract_workflow_run_blocks(workflow_text):
        for raw_line in block.splitlines():
            trimmed = raw_line.strip()
            if not trimmed or trimmed.startswith("#"):
                continue

            for match in _LOCAL_GATE_SCRIPT_RE.finditer(trimmed):
                norm = normalize_repo_path(match.group(1))
                if "/node_modules/" in f"/{norm}":
                    continue
                refs.add(norm)

            for match in _PYTHON_MODULE_TOOLS_RE.finditer(trimmed):
                mod_name = match.group(1)
                refs.add(normalize_repo_path(mod_name.replace(".", "/") + ".py"))

            if _RUFF_CMD_RE.search(trimmed):
                cfg_match = _CONFIG_FLAG_RE.search(trimmed)
                refs.add(
                    normalize_repo_path(cfg_match.group(1))
                    if cfg_match
                    else "pyproject.toml"
                )

            if _STYLELINT_CMD_RE.search(trimmed):
                cfg_match = _CONFIG_FLAG_RE.search(trimmed)
                refs.add(
                    normalize_repo_path(cfg_match.group(1))
                    if cfg_match
                    else ".stylelintrc.json"
                )

            if _ESLINT_CMD_RE.search(trimmed):
                cfg_match = _CONFIG_FLAG_RE.search(trimmed)
                refs.add(
                    normalize_repo_path(cfg_match.group(1))
                    if cfg_match
                    else "eslint.config.mjs"
                )
    return refs


def is_exempt_workflow_script(
    repo_rel_path: str,
    *,
    exempt_scripts: Iterable[str] = WORKFLOW_GATE_EXEMPT_SCRIPTS,
    exempt_globs: Sequence[str] = WORKFLOW_GATE_EXEMPT_GLOBS,
) -> bool:
    """Return True if repo_rel_path is an explicitly allowlisted non-gate workflow script."""
    norm = normalize_repo_path(repo_rel_path)
    exempt_set = {normalize_repo_path(p) for p in exempt_scripts}
    if norm in exempt_set:
        return True
    return any(fnmatch.fnmatchcase(norm, pattern) for pattern in exempt_globs)


def is_protected_trust_root_path(
    repo_rel_path: str,
    protected_files: Sequence[str] = check_trust_root.PROTECTED_TRUST_ROOT_FILES,
) -> bool:
    """Return True if repo_rel_path is covered by PROTECTED_TRUST_ROOT_FILES."""
    norm = normalize_repo_path(repo_rel_path)
    if not norm:
        return False
    normalized_protected = [
        normalize_repo_path(p) for p in protected_files if normalize_repo_path(p)
    ]
    prefixes = tuple(p for p in normalized_protected if p.endswith("/"))
    exact = {p for p in normalized_protected if not p.endswith("/")}
    return norm in exact or any(norm.startswith(prefix) for prefix in prefixes)


def audit_workflow_gate_parity(
    workflow_contents: Dict[str, str],
    *,
    protected_files: Sequence[str] = check_trust_root.PROTECTED_TRUST_ROOT_FILES,
    exempt_scripts: Iterable[str] = WORKFLOW_GATE_EXEMPT_SCRIPTS,
    exempt_globs: Sequence[str] = WORKFLOW_GATE_EXEMPT_GLOBS,
) -> Tuple[int, int, Dict[str, List[str]]]:
    """Audit workflow `run:` invocations against PROTECTED_TRUST_ROOT_FILES."""
    gate_to_workflows: Dict[str, set[str]] = {}
    for wf_name, wf_text in sorted(workflow_contents.items()):
        for ref in extract_workflow_gate_references(wf_text):
            if is_exempt_workflow_script(
                ref, exempt_scripts=exempt_scripts, exempt_globs=exempt_globs
            ):
                continue
            gate_to_workflows.setdefault(ref, set()).add(wf_name)

    unprotected: Dict[str, List[str]] = {}
    protected_count = 0
    for gate_path, wf_names in sorted(gate_to_workflows.items()):
        if is_protected_trust_root_path(gate_path, protected_files=protected_files):
            protected_count += 1
        else:
            unprotected[gate_path] = sorted(wf_names)

    return len(gate_to_workflows), protected_count, unprotected


def load_pre_commit_config(pre_commit_path: Path) -> str:
    """Load `.pre-commit-config.yaml` content (fails closed if missing)."""
    if not pre_commit_path.is_file():
        raise RuntimeError(
            f"Pre-commit config file not found (failing closed): {pre_commit_path}"
        )
    return pre_commit_path.read_text(encoding="utf-8")


def extract_pre_commit_hook_files_regex(
    pre_commit_text: str,
    hook_id: str = PRE_COMMIT_TRUST_ROOT_HOOK_ID,
) -> re.Pattern[str]:
    """Parse and compile the `files:` regex for a hook in `.pre-commit-config.yaml`."""
    lines = pre_commit_text.splitlines()
    hook_header_re = re.compile(rf"^(\s*)-\s+id:\s*{re.escape(hook_id)}\s*(?:#.*)?$")
    hook_start: Optional[int] = None
    hook_indent = 0
    for idx, line in enumerate(lines):
        match = hook_header_re.match(line)
        if match:
            hook_start = idx
            hook_indent = len(match.group(1))
            break

    if hook_start is None:
        raise ValueError(
            f"Pre-commit hook '{hook_id}' not found in {DEFAULT_PRE_COMMIT_REL}."
        )

    files_line_re = re.compile(r"^\s+files:\s*(.+?)\s*$")
    raw_pattern: Optional[str] = None
    for line in lines[hook_start + 1 :]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent <= hook_indent:
            break
        files_match = files_line_re.match(line)
        if files_match:
            raw_pattern = files_match.group(1).strip()
            break

    if not raw_pattern:
        raise ValueError(
            f"Pre-commit hook '{hook_id}' is missing a `files:` regex in {DEFAULT_PRE_COMMIT_REL}."
        )

    if (
        raw_pattern.startswith("'")
        and raw_pattern.endswith("'")
        and len(raw_pattern) >= 2
    ) or (
        raw_pattern.startswith('"')
        and raw_pattern.endswith('"')
        and len(raw_pattern) >= 2
    ):
        raw_pattern = raw_pattern[1:-1]

    if not raw_pattern:
        raise ValueError(
            f"Pre-commit hook '{hook_id}' defines an empty `files:` regex in {DEFAULT_PRE_COMMIT_REL}."
        )

    try:
        return re.compile(raw_pattern)
    except re.error as exc:
        raise ValueError(
            f"Pre-commit hook '{hook_id}' defines an invalid `files:` regex: {exc}"
        ) from exc


def audit_pre_commit_trust_root_parity(
    pre_commit_text: str,
    *,
    protected_files: Sequence[str] = check_trust_root.PROTECTED_TRUST_ROOT_FILES,
    hook_id: str = PRE_COMMIT_TRUST_ROOT_HOOK_ID,
) -> Tuple[int, int, List[str], Optional[str]]:
    """Verify the `check-trust-root` hook `files:` regex matches every protected entry."""
    normalized_entries = [
        normalize_repo_path(p) for p in protected_files if normalize_repo_path(p)
    ]
    total = len(normalized_entries)
    if total == 0:
        return (
            0,
            0,
            [],
            "PROTECTED_TRUST_ROOT_FILES is empty (failing closed).",
        )

    try:
        files_re = extract_pre_commit_hook_files_regex(pre_commit_text, hook_id=hook_id)
    except ValueError as exc:
        return total, 0, normalized_entries, str(exc)

    unmatched: List[str] = []
    matched_count = 0
    for entry in normalized_entries:
        probe_path = (
            f"{entry.rstrip('/')}/__trust_root_probe__"
            if entry.endswith("/")
            else entry
        )
        if files_re.search(probe_path):
            matched_count += 1
        else:
            unmatched.append(entry)

    return total, matched_count, unmatched, None


def evaluate_parity(
    codeowners_text: str,
    tracked_files: Iterable[str],
    *,
    required_owner: str = REQUIRED_OWNER,
    core_domains: Sequence[Tuple[str, Sequence[str]]] = CORE_SECURITY_BOUNDARY_DOMAINS,
    required_governance_paths: Sequence[str] = REQUIRED_GOVERNANCE_PATHS,
    check_dead_rules: bool = True,
    workflow_contents: Optional[Dict[str, str]] = None,
    protected_trust_root_files: Sequence[
        str
    ] = check_trust_root.PROTECTED_TRUST_ROOT_FILES,
    check_workflow_gates: bool = True,
    pre_commit_text: Optional[str] = None,
    check_pre_commit_trust_root: bool = True,
    core_domains_1_to_6: Sequence[
        Tuple[str, Sequence[str]]
    ] = _CORE_SECURITY_BOUNDARY_DOMAINS_1_TO_6,
    check_reverse_trigger_parity: bool = True,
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
        probe_path = (
            f"{norm.rstrip('/')}/__codeowners_probe__" if norm.endswith("/") else norm
        )
        owners = resolve_owners(rules, probe_path)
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

    # 5. Workflow-to-guard parity: every non-exempt gate script / lint config
    # invoked in `.github/workflows/*.yml` must be in PROTECTED_TRUST_ROOT_FILES.
    workflow_gates_total = 0
    workflow_gates_protected = 0
    unprotected_workflow_gates: Dict[str, List[str]] = {}
    if check_workflow_gates:
        wf_map = (
            workflow_contents
            if workflow_contents is not None
            else load_workflow_files(REPO_ROOT / DEFAULT_WORKFLOWS_REL)
        )
        if not wf_map:
            errors.append(
                "No workflow YAML files provided for workflow-to-guard parity audit."
            )
        else:
            (
                workflow_gates_total,
                workflow_gates_protected,
                unprotected_workflow_gates,
            ) = audit_workflow_gate_parity(
                wf_map,
                protected_files=protected_trust_root_files,
            )
            if unprotected_workflow_gates:
                details = ", ".join(
                    f"{gate} ({', '.join(wfs)})"
                    for gate, wfs in sorted(unprotected_workflow_gates.items())
                )
                errors.append(
                    "Unregistered workflow gate script(s) or lint config(s) missing from "
                    f"PROTECTED_TRUST_ROOT_FILES in tools/check_trust_root.py: {details}. "
                    "Add them to PROTECTED_TRUST_ROOT_FILES, REQUIRED_CODEOWNERS_PATHS, "
                    "and .github/CODEOWNERS (or document a non-gate exemption in "
                    "WORKFLOW_GATE_EXEMPT_SCRIPTS)."
                )

    # 6. Pre-commit trust-root parity: `check-trust-root` hook `files:` regex in
    # `.pre-commit-config.yaml` must match every entry in PROTECTED_TRUST_ROOT_FILES.
    pre_commit_trust_root_total = 0
    pre_commit_trust_root_matched = 0
    unmatched_pre_commit_trust_root: List[str] = []
    if check_pre_commit_trust_root:
        pc_text = (
            pre_commit_text
            if pre_commit_text is not None
            else load_pre_commit_config(REPO_ROOT / DEFAULT_PRE_COMMIT_REL)
        )
        (
            pre_commit_trust_root_total,
            pre_commit_trust_root_matched,
            unmatched_pre_commit_trust_root,
            pre_commit_error,
        ) = audit_pre_commit_trust_root_parity(
            pc_text,
            protected_files=protected_trust_root_files,
        )
        if pre_commit_error is not None:
            errors.append(
                f"Pre-commit trust-root parity check failed: {pre_commit_error}"
            )
        elif unmatched_pre_commit_trust_root:
            errors.append(
                f"Pre-commit hook '{PRE_COMMIT_TRUST_ROOT_HOOK_ID}' in "
                f"{DEFAULT_PRE_COMMIT_REL} does not match "
                f"{len(unmatched_pre_commit_trust_root)} of "
                f"{pre_commit_trust_root_total} PROTECTED_TRUST_ROOT_FILES "
                "entries: "
                + ", ".join(unmatched_pre_commit_trust_root)
                + ". Update the `files:` regex in .pre-commit-config.yaml."
            )

    # 7. Reverse-parity invariant: every tracked file in Domains 1-6
    # (_CORE_SECURITY_BOUNDARY_DOMAINS_1_TO_6) must match at least one category
    # in TRIGGER_RULES in tools/check_threat_model_sync.py.
    reverse_seen: set[str] = set()
    reverse_covered_set: set[str] = set()
    uncovered_core_by_trigger: Dict[str, List[str]] = {}
    if check_reverse_trigger_parity:
        for domain_name, domain_paths in core_domains_1_to_6:
            for raw_path in domain_paths:
                norm = normalize_repo_path(raw_path)
                if not norm or norm not in tracked_set:
                    continue
                reverse_seen.add(norm)
                if check_threat_model_sync.match_trigger_categories(norm):
                    reverse_covered_set.add(norm)
                else:
                    domain_uncovered = uncovered_core_by_trigger.setdefault(
                        domain_name, []
                    )
                    if norm not in domain_uncovered:
                        domain_uncovered.append(norm)

        if uncovered_core_by_trigger:
            for domain, paths in sorted(uncovered_core_by_trigger.items()):
                errors.append(
                    f"Core boundary domain '{domain}' has tracked file(s) not matched "
                    "by TRIGGER_RULES in tools/check_threat_model_sync.py: "
                    + ", ".join(sorted(paths))
                    + ". Add them to TRIGGER_RULES in tools/check_threat_model_sync.py."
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
        workflow_gates_total=workflow_gates_total,
        workflow_gates_protected=workflow_gates_protected,
        unprotected_workflow_gates=unprotected_workflow_gates,
        pre_commit_trust_root_total=pre_commit_trust_root_total,
        pre_commit_trust_root_matched=pre_commit_trust_root_matched,
        unmatched_pre_commit_trust_root=unmatched_pre_commit_trust_root,
        reverse_trigger_total=len(reverse_seen),
        reverse_trigger_covered=len(reverse_covered_set),
        uncovered_core_by_trigger=uncovered_core_by_trigger,
    )


def format_markdown_summary(report: ParityReport) -> str:
    lines: List[str] = [
        "## CODEOWNERS Security-Boundary Parity Gate",
        "",
        f"- **Status:** {'PASS' if report.passed else 'FAIL'}",
        f"- **Core security-boundary files covered:** {report.core_covered}/{report.core_total}",
        f"- **Core Domains 1-6 reverse TRIGGER_RULES parity:** {report.reverse_trigger_covered}/{report.reverse_trigger_total}",
        f"- **TRIGGER_RULES tracked files covered:** {report.trigger_covered}/{report.trigger_total}",
        f"- **Workflow gate scripts/configs protected:** {report.workflow_gates_protected}/{report.workflow_gates_total}",
        f"- **Pre-commit trust-root entries matched:** {report.pre_commit_trust_root_matched}/{report.pre_commit_trust_root_total}",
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
        f"Core-to-TRIGGER_RULES parity    : {report.reverse_trigger_covered}/{report.reverse_trigger_total}"
    )
    print(
        f"TRIGGER_RULES tracked coverage  : {report.trigger_covered}/{report.trigger_total}"
    )
    print(
        f"Workflow gate scripts protected : {report.workflow_gates_protected}/{report.workflow_gates_total}"
    )
    print(
        f"Pre-commit trust-root entries   : {report.pre_commit_trust_root_matched}/{report.pre_commit_trust_root_total}"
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

    if report.unprotected_workflow_gates:
        print("")
        print("Unregistered workflow gate scripts / lint configs:")
        for gate_path, wf_names in sorted(report.unprotected_workflow_gates.items()):
            print(f"  - {gate_path} (referenced in: {', '.join(wf_names)})")

    if report.unmatched_pre_commit_trust_root:
        print("")
        print("Unmatched pre-commit check-trust-root entries:")
        for entry in report.unmatched_pre_commit_trust_root:
            print(f"  - {entry}")

    if report.uncovered_core_by_trigger:
        print("")
        print("Core security-boundary files missing from TRIGGER_RULES:")
        for domain, paths in sorted(report.uncovered_core_by_trigger.items()):
            for path in sorted(paths):
                print(f"  - [{domain}] {path}")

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
        workflow_contents = load_workflow_files(repo_root / DEFAULT_WORKFLOWS_REL)
        pre_commit_text = load_pre_commit_config(repo_root / DEFAULT_PRE_COMMIT_REL)
        report = evaluate_parity(
            codeowners_text,
            tracked_files,
            required_owner=args.owner,
            workflow_contents=workflow_contents,
            pre_commit_text=pre_commit_text,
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
