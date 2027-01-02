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
  5. Every non-exempt local gate script, lint configuration, and CI dependency
     manifest/lockfile (`pip install -r`, `npm ci --prefix`) invoked by
     `.github/workflows/*.yml` is registered in `PROTECTED_TRUST_ROOT_FILES`
     in `tools/check_trust_root.py` (fail-closed workflow-to-guard parity).
  6. The `check-trust-root` hook `files:` regex in `.pre-commit-config.yaml`
     matches every entry in `PROTECTED_TRUST_ROOT_FILES` in
     `tools/check_trust_root.py` (fail-closed pre-commit trust-root parity).
  7. Every tracked file in `_CORE_SECURITY_BOUNDARY_DOMAINS_1_TO_6` (Domains
     1-6) matches at least one category in `TRIGGER_RULES` in
     `tools/check_threat_model_sync.py` (fail-closed reverse-parity invariant).
  8. Every non-exempt transitive local Python import of a file in
     `PROTECTED_TRUST_ROOT_FILES` is registered in `PROTECTED_TRUST_ROOT_FILES`
     and `.github/CODEOWNERS`, and every non-exempt transitive local Python
     import of a file in `CORE_SECURITY_BOUNDARY_DOMAINS` is owned in
     `.github/CODEOWNERS` (fail-closed AST import-closure parity).

Uses Python 3.12 standard library modules and existing repository modules only.
Exits 0 on full parity and 1 on any coverage gap, dead rule, or error.
"""

from __future__ import annotations

import argparse
import ast
import dataclasses
import fnmatch
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath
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
DEFAULT_TRUST_ROOT_REL = "tools/check_trust_root.py"
PRE_COMMIT_TRUST_ROOT_HOOK_ID = "check-trust-root"
REQUIRED_APPROVAL_LABEL = check_trust_root.REQUIRED_APPROVAL_LABEL
_TRUST_ROOT_PATH_CONSTANTS: Tuple[str, ...] = (
    "PROTECTED_TRUST_ROOT_FILES",
    "REQUIRED_CODEOWNERS_PATHS",
)

# Explicit allowlist for non-gate scripts invoked in `.github/workflows/*.yml`.
# Unit test runners under tools/tests/ and tests/ui/ are test suites rather than merge-gate scripts.
WORKFLOW_GATE_EXEMPT_GLOBS: Tuple[str, ...] = (
    "tools/tests/test_*.py",
    "tests/ui/test_*.js",
    "tests/test_*.mjs",
    "tests/test_*.cjs",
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

# Documented exemptions for local Python modules imported by PROTECTED_TRUST_ROOT_FILES
# that are intentionally excluded from `trust-root-approved` (e.g., runtime policy/sandbox
# targets or release packagers owned in CODEOWNERS, or test fixtures).
# Adding a new helper imported by a trust-root file must register it in
# PROTECTED_TRUST_ROOT_FILES, .github/CODEOWNERS, and .pre-commit-config.yaml
# rather than silently omitting it.
TRUST_ROOT_IMPORT_EXEMPTIONS: Dict[str, str] = {
    "research/pai_core_bridge.py": (
        "Domain 5 runtime Rust policy bridge imported by research/updater.py and CI runners "
        "(owned in CODEOWNERS; excluded from trust-root-approved so runtime bridge changes do not "
        "require trust-root-approved)."
    ),
    "research/sandbox_win32.py": (
        "Domain 1 Win32 containment probe target imported by tools/ci_gate_runner.py "
        "(owned in Domain 1 CODEOWNERS)."
    ),
    "research/sandbox_linux.py": (
        "Domain 1 Linux containment probe target imported by tools/ci_gate_runner.py "
        "(owned in Domain 1 CODEOWNERS)."
    ),
    "research/pai.py": (
        "CLI entrypoint exercised by tools/windows_parity_run.py (owned in CODEOWNERS)."
    ),
    "research/tests/test_updater_differential.py": (
        "Differential unit test fixture imported by tools/windows_parity_run.py."
    ),
    "packaging/build_payload.py": (
        "Domain 2 release payload builder imported by tools/check_pins.py "
        "(owned via /packaging/ in Domain 2 CODEOWNERS)."
    ),
    "packaging/build_portable_zip.py": (
        "Domain 2 portable archive builder imported by tools/finalize_signed_release.py "
        "(owned via /packaging/ in Domain 2 CODEOWNERS)."
    ),
    "tools/package_release.py": (
        "Domain 2 release artifact packager imported by tools/finalize_signed_release.py "
        "(owned in Domain 2 CODEOWNERS; also exempt in WORKFLOW_GATE_EXEMPT_SCRIPTS)."
    ),
    "tools/verify_release_archive.py": (
        "Domain 2 release archive verifier imported by tools/finalize_signed_release.py "
        "(owned in Domain 2 CODEOWNERS; also exempt in WORKFLOW_GATE_EXEMPT_SCRIPTS)."
    ),
    "tools/sign_catalog.py": (
        "Domain 2 offline catalog signing helper imported by tools/sign_exact_manifest.py "
        "(owned in Domain 2 CODEOWNERS)."
    ),
    "desktop/bridge/router.py": (
        "Domain 6 runtime bridge route registry imported by desktop/scripts/validate_bridge_routes.py "
        "(owned via /desktop/bridge/ in Domain 6 CODEOWNERS; excluded from trust-root-approved so "
        "routine bridge route changes do not require trust-root-approved)."
    ),
    "desktop/bridge/routes/__init__.py": (
        "Domain 6 runtime bridge routes package imported by desktop/scripts/validate_bridge_routes.py "
        "(owned via /desktop/bridge/ in Domain 6 CODEOWNERS; excluded from trust-root-approved so "
        "routine bridge route changes do not require trust-root-approved)."
    ),
}

# Documented exemptions for non-boundary utility modules or test fixtures imported
# transitively by CORE_SECURITY_BOUNDARY_DOMAINS Python files.
CORE_BOUNDARY_IMPORT_EXEMPTIONS: Dict[str, str] = {
    "research/eval_sets/hidden_tests/test_coding_tasks.py": (
        "Frozen evaluation test fixture imported by research/eval_harness.py."
    ),
    "research/eval_sets/hidden_tests/test_coding_tasks_holdout.py": (
        "Frozen evaluation holdout test fixture imported by research/eval_harness.py."
    ),
    "research/tests/test_updater_differential.py": (
        "Differential unit test fixture imported by tools/windows_parity_run.py."
    ),
    "research/code_extraction.py": (
        "Non-boundary code-block extraction utility imported transitively via "
        "tools/windows_parity_run.py -> research/pai.py."
    ),
    "research/desktop_hook.py": (
        "Non-boundary desktop launch subprocess hook imported transitively via "
        "tools/windows_parity_run.py -> research/pai.py."
    ),
    "research/forecast_engine.py": (
        "Non-boundary forecasting utility imported transitively via "
        "tools/windows_parity_run.py -> research/pai.py."
    ),
    "research/stylometry.py": (
        "Non-boundary text stylometry utility imported transitively via "
        "tools/windows_parity_run.py -> research/pai.py."
    ),
    "research/thinking_engine.py": (
        "Non-boundary reasoning helper imported transitively via "
        "tools/windows_parity_run.py -> research/pai.py."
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
            "research/atomic_io.py",
            "research/hash_utils.py",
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
            "tools/finalize_signed_release.py",
            "tools/sign_exact_manifest.py",
            "tools/publish_release.py",
            "tools/verify_release_archive.py",
            "tools/package_release.py",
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
            "research/model_hub.py",
            "research/memory_optimizer.py",
            "research/memory_probe.py",
            "research/model_family_spec.py",
            "research/model_profiles.json",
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
            "desktop/attachment_vault.py",
            "desktop/linux_portal.py",
            "desktop/platform_ops.py",
            "desktop/desktop_launcher.py",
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


def build_required_governance_paths(
    required_codeowners_paths: Sequence[str],
    protected_trust_root_files: Sequence[str],
) -> Tuple[str, ...]:
    """Derive deduplicated merge-gate governance paths from trust-root constants."""
    return _dedupe_paths(
        (
            DEFAULT_PRE_COMMIT_REL,
            *required_codeowners_paths,
            *protected_trust_root_files,
        )
    )


# Derived directly from tools/check_trust_root.py so merge-gate governance
# paths cannot drift between trust-root-guard and codeowners-parity.
REQUIRED_GOVERNANCE_PATHS: Tuple[str, ...] = build_required_governance_paths(
    check_trust_root.REQUIRED_CODEOWNERS_PATHS,
    check_trust_root.PROTECTED_TRUST_ROOT_FILES,
)

_DOMAINS_1_TO_6_FILES: set[str] = {
    path
    for _, domain_paths in _CORE_SECURITY_BOUNDARY_DOMAINS_1_TO_6
    for path in domain_paths
}


def build_core_security_boundary_domains(
    required_governance_paths: Sequence[str],
) -> Tuple[Tuple[str, Tuple[str, ...]], ...]:
    """Build all 7 core security-boundary domains using the active governance path list."""
    domain_7_governance_files: Tuple[str, ...] = _dedupe_paths(
        (
            "docs/CONSTITUTION.md",
            "docs/TRUST_BOUNDARY_DIAGRAM.md",
            "docs/STRIDE_THREAT_MODEL.md",
            "docs/THREAT_MODEL.md",
            ".github/CODEOWNERS",
            ".github/workflows/windows-ci.yml",
            *(
                path
                for path in required_governance_paths
                if not path.endswith("/") and path not in _DOMAINS_1_TO_6_FILES
            ),
        )
    )
    return (
        *_CORE_SECURITY_BOUNDARY_DOMAINS_1_TO_6,
        (
            "Threat-model docs and merge-gate governance",
            domain_7_governance_files,
        ),
    )


# Verified core security-boundary files across all 7 architectural domains.
CORE_SECURITY_BOUNDARY_DOMAINS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    build_core_security_boundary_domains(REQUIRED_GOVERNANCE_PATHS)
)
_DOMAIN_7_GOVERNANCE_FILES: Tuple[str, ...] = CORE_SECURITY_BOUNDARY_DOMAINS[-1][1]


def _iter_assigned_names(target: ast.AST) -> List[str]:
    """Return all identifier names bound by an assignment or delete target."""
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        names: List[str] = []
        for elt in target.elts:
            names.extend(_iter_assigned_names(elt))
        return names
    if isinstance(target, ast.Starred):
        return _iter_assigned_names(target.value)
    return []


def _extract_static_str_sequence(
    value_node: ast.expr,
    target_name: str,
    str_constants: Dict[str, str],
    filename: str,
) -> Tuple[str, ...]:
    """Extract a static tuple/list of string literals or module-level string constants."""
    lineno = getattr(value_node, "lineno", "?")
    if not isinstance(value_node, (ast.Tuple, ast.List)):
        raise ValueError(
            f"{filename}:{lineno}: {target_name} must be a static tuple or list literal, "
            f"got {type(value_node).__name__} (failing closed)."
        )

    items: List[str] = []
    for elt in value_node.elts:
        elt_line = getattr(elt, "lineno", lineno)
        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
            raw_value = elt.value
        elif isinstance(elt, ast.Name):
            if elt.id not in str_constants:
                raise ValueError(
                    f"{filename}:{elt_line}: {target_name} references unknown or non-constant "
                    f"name '{elt.id}' (failing closed)."
                )
            raw_value = str_constants[elt.id]
        else:
            raise ValueError(
                f"{filename}:{elt_line}: {target_name} contains disallowed non-literal AST "
                f"node {type(elt).__name__} (failing closed)."
            )

        norm = normalize_repo_path(raw_value)
        if not norm:
            raise ValueError(
                f"{filename}:{elt_line}: {target_name} contains an empty path entry (failing closed)."
            )
        items.append(norm)

    deduped = _dedupe_paths(items)
    if not deduped:
        raise ValueError(
            f"{filename}:{lineno}: {target_name} must not be empty (failing closed)."
        )
    return deduped


def _iter_nested_stmt_blocks(stmt: ast.stmt) -> Iterable[Sequence[ast.stmt]]:
    """Yield nested statement blocks contained directly within compound statements."""
    if isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While)):
        yield stmt.body
        if stmt.orelse:
            yield stmt.orelse
    elif isinstance(stmt, (ast.With, ast.AsyncWith)):
        yield stmt.body
    elif isinstance(stmt, ast.Try):
        yield stmt.body
        for handler in stmt.handlers:
            yield handler.body
        if stmt.orelse:
            yield stmt.orelse
        if stmt.finalbody:
            yield stmt.finalbody
    elif hasattr(ast, "TryStar") and isinstance(stmt, ast.TryStar):
        yield stmt.body
        for handler in stmt.handlers:
            yield handler.body
        if stmt.orelse:
            yield stmt.orelse
        if stmt.finalbody:
            yield stmt.finalbody
    elif hasattr(ast, "Match") and isinstance(stmt, ast.Match):
        for case in stmt.cases:
            yield case.body


def _check_nested_module_mutations(
    stmts: Sequence[ast.stmt],
    filename: str,
    tainted_names: set[str],
    str_constants: Dict[str, str],
) -> None:
    """Reject module-level conditional/nested mutations of trust-root path constants
    and taint any other module-level names mutated inside nested blocks.
    """
    stack: List[Sequence[ast.stmt]] = [stmts]
    while stack:
        current_block = stack.pop()
        for stmt in current_block:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    for name in _iter_assigned_names(target):
                        if name in _TRUST_ROOT_PATH_CONSTANTS:
                            raise ValueError(
                                f"{filename}:{stmt.lineno}: conditional or nested assignment to "
                                f"{name} is not allowed (failing closed)."
                            )
                        tainted_names.add(name)
                        str_constants.pop(name, None)
            elif isinstance(stmt, ast.AnnAssign):
                for name in _iter_assigned_names(stmt.target):
                    if name in _TRUST_ROOT_PATH_CONSTANTS:
                        raise ValueError(
                            f"{filename}:{stmt.lineno}: conditional or nested annotated assignment "
                            f"to {name} is not allowed (failing closed)."
                        )
                    tainted_names.add(name)
                    str_constants.pop(name, None)
            elif isinstance(stmt, ast.AugAssign):
                for name in _iter_assigned_names(stmt.target):
                    if name in _TRUST_ROOT_PATH_CONSTANTS:
                        raise ValueError(
                            f"{filename}:{stmt.lineno}: conditional or nested augmented assignment "
                            f"to {name} is not allowed (failing closed)."
                        )
                    tainted_names.add(name)
                    str_constants.pop(name, None)
            elif isinstance(stmt, ast.Delete):
                for target in stmt.targets:
                    for name in _iter_assigned_names(target):
                        if name in _TRUST_ROOT_PATH_CONSTANTS:
                            raise ValueError(
                                f"{filename}:{stmt.lineno}: conditional or nested deletion of "
                                f"{name} is not allowed (failing closed)."
                            )
                        tainted_names.add(name)
                        str_constants.pop(name, None)
            else:
                for nested_block in _iter_nested_stmt_blocks(stmt):
                    stack.append(nested_block)


def parse_trust_root_protected_paths_ast(
    source_text: str,
    *,
    filename: str = DEFAULT_TRUST_ROOT_REL,
) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """Statically parse PROTECTED_TRUST_ROOT_FILES and REQUIRED_CODEOWNERS_PATHS via AST.

    Never imports or executes PR HEAD Python code. Resolves single-assignment
    module-level string literal constants (such as CODEOWNERS_REL_PATH) and fails
    closed on any call, attribute, comprehension, unknown/reassigned name, syntax
    error, duplicate/nested mutation, or empty path list.
    """
    try:
        tree = ast.parse(source_text, filename=filename)
    except (SyntaxError, ValueError) as exc:
        raise ValueError(
            f"Failed to parse {filename} via AST (failing closed): {exc}"
        ) from exc

    str_constants: Dict[str, str] = {}
    tainted_names: set[str] = set()
    parsed_targets: Dict[str, Tuple[str, ...]] = {}

    def _taint_name(name: str) -> None:
        tainted_names.add(name)
        str_constants.pop(name, None)

    def _record_str_constant(name: str, value: str) -> None:
        if name in tainted_names or name in str_constants:
            _taint_name(name)
        else:
            str_constants[name] = value

    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    name = target.id
                    if name in _TRUST_ROOT_PATH_CONSTANTS:
                        if name in parsed_targets:
                            raise ValueError(
                                f"{filename}:{stmt.lineno}: duplicate assignment to {name} "
                                "(failing closed)."
                            )
                        parsed_targets[name] = _extract_static_str_sequence(
                            stmt.value, name, str_constants, filename
                        )
                        _taint_name(name)
                    elif isinstance(stmt.value, ast.Constant) and isinstance(
                        stmt.value.value, str
                    ):
                        _record_str_constant(name, stmt.value.value)
                    else:
                        _taint_name(name)
                else:
                    for name in _iter_assigned_names(target):
                        if name in _TRUST_ROOT_PATH_CONSTANTS:
                            raise ValueError(
                                f"{filename}:{stmt.lineno}: unpacking assignment to {name} "
                                "is not allowed (failing closed)."
                            )
                        _taint_name(name)
        elif isinstance(stmt, ast.AnnAssign):
            if isinstance(stmt.target, ast.Name):
                name = stmt.target.id
                if name in _TRUST_ROOT_PATH_CONSTANTS:
                    if stmt.value is None:
                        raise ValueError(
                            f"{filename}:{stmt.lineno}: {name} annotation without value "
                            "is not allowed (failing closed)."
                        )
                    if name in parsed_targets:
                        raise ValueError(
                            f"{filename}:{stmt.lineno}: duplicate assignment to {name} "
                            "(failing closed)."
                        )
                    parsed_targets[name] = _extract_static_str_sequence(
                        stmt.value, name, str_constants, filename
                    )
                    _taint_name(name)
                elif (
                    stmt.value is not None
                    and isinstance(stmt.value, ast.Constant)
                    and isinstance(stmt.value.value, str)
                ):
                    _record_str_constant(name, stmt.value.value)
                elif stmt.value is not None:
                    _taint_name(name)
        elif isinstance(stmt, ast.AugAssign):
            for name in _iter_assigned_names(stmt.target):
                if name in _TRUST_ROOT_PATH_CONSTANTS:
                    raise ValueError(
                        f"{filename}:{stmt.lineno}: augmented assignment to {name} "
                        "is not allowed (failing closed)."
                    )
                _taint_name(name)
        elif isinstance(stmt, ast.Delete):
            for target in stmt.targets:
                for name in _iter_assigned_names(target):
                    if name in _TRUST_ROOT_PATH_CONSTANTS:
                        raise ValueError(
                            f"{filename}:{stmt.lineno}: deleting {name} is not allowed "
                            "(failing closed)."
                        )
                    _taint_name(name)
        elif not isinstance(
            stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            for nested_block in _iter_nested_stmt_blocks(stmt):
                _check_nested_module_mutations(
                    nested_block, filename, tainted_names, str_constants
                )

    for required_name in _TRUST_ROOT_PATH_CONSTANTS:
        if required_name not in parsed_targets:
            raise ValueError(
                f"{filename}: missing required module-level constant {required_name} "
                "(failing closed)."
            )

    return (
        parsed_targets["PROTECTED_TRUST_ROOT_FILES"],
        parsed_targets["REQUIRED_CODEOWNERS_PATHS"],
    )


def load_head_trust_root_paths(
    repo_root: Path,
) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """Read and statically parse PR HEAD protected path tuples from --repo-root."""
    trust_root_path = repo_root / DEFAULT_TRUST_ROOT_REL
    if not trust_root_path.is_file():
        raise RuntimeError(
            f"Trust-root guard file not found (failing closed): {trust_root_path}"
        )
    source_text = trust_root_path.read_text(encoding="utf-8")
    return parse_trust_root_protected_paths_ast(
        source_text, filename=str(trust_root_path)
    )


def validate_monotonic_trust_root_paths(
    head_protected_files: Sequence[str],
    head_required_codeowners_paths: Sequence[str],
    *,
    base_protected_files: Sequence[str] = check_trust_root.PROTECTED_TRUST_ROOT_FILES,
    base_required_codeowners_paths: Sequence[
        str
    ] = check_trust_root.REQUIRED_CODEOWNERS_PATHS,
    pr_labels: Iterable[str] = (),
    approval_label: str = REQUIRED_APPROVAL_LABEL,
) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """Verify PR HEAD protected path tuples are a monotonic superset of BASE_REF.

    Fails closed if any BASE_REF entry is missing from PR HEAD unless `approval_label`
    (`trust-root-approved`) is present in `pr_labels`.
    """
    norm_base_protected = _dedupe_paths(base_protected_files)
    norm_base_required = _dedupe_paths(base_required_codeowners_paths)
    norm_head_protected = _dedupe_paths(head_protected_files)
    norm_head_required = _dedupe_paths(head_required_codeowners_paths)

    if not norm_base_protected:
        raise ValueError(
            "BASE_REF PROTECTED_TRUST_ROOT_FILES is empty (failing closed)."
        )
    if not norm_base_required:
        raise ValueError(
            "BASE_REF REQUIRED_CODEOWNERS_PATHS is empty (failing closed)."
        )
    if not norm_head_protected:
        raise ValueError(
            "PR HEAD PROTECTED_TRUST_ROOT_FILES is empty (failing closed)."
        )
    if not norm_head_required:
        raise ValueError("PR HEAD REQUIRED_CODEOWNERS_PATHS is empty (failing closed).")

    removed_protected = sorted(set(norm_base_protected) - set(norm_head_protected))
    removed_required = sorted(set(norm_base_required) - set(norm_head_required))

    labels_set = {label.strip() for label in pr_labels if label.strip()}
    if (removed_protected or removed_required) and approval_label not in labels_set:
        details: List[str] = []
        if removed_protected:
            details.append(
                "PROTECTED_TRUST_ROOT_FILES removed: " + ", ".join(removed_protected)
            )
        if removed_required:
            details.append(
                "REQUIRED_CODEOWNERS_PATHS removed: " + ", ".join(removed_required)
            )
        raise ValueError(
            "PR HEAD tools/check_trust_root.py removes BASE_REF protected path(s) "
            f"without '{approval_label}' label (failing closed): " + "; ".join(details)
        )

    return norm_head_protected, norm_head_required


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
    trust_root_imports_total: int = 0
    trust_root_imports_protected: int = 0
    unprotected_trust_root_imports: Dict[str, List[str]] = dataclasses.field(
        default_factory=dict
    )
    core_imports_total: int = 0
    core_imports_owned: int = 0
    unowned_transitive_imports: Dict[str, List[str]] = dataclasses.field(
        default_factory=dict
    )
    ast_parse_errors: List[str] = dataclasses.field(default_factory=list)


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
_WORKING_DIR_KEY_RE = re.compile(r"^(\s*(?:-\s+)?)working-directory:\s*(.+?)\s*$")
_STEP_ITEM_RE = re.compile(r"^(\s*)-\s+")
_BLOCK_SCALAR_RE = re.compile(r"^[|>][+-]?\d*(?:\s+#.*)?$")
_LOCAL_GATE_SCRIPT_RE = re.compile(
    r"(?<![A-Za-z0-9_./\\-])(?:\.[/\\])?"
    r"((?:tools|desktop[/\\]scripts|\.github[/\\]scripts)[/\\][A-Za-z0-9_./\\-]+\.(?:py|js|mjs|cjs|sh|ps1))"
    r"(?![A-Za-z0-9_./\\-])"
)
_PYTHON_MODULE_TOOLS_RE = re.compile(
    r"\bpython(?:3(?:\.\d+)?)?\s+-m\s+(tools\.[A-Za-z0-9_]+)\b"
)
_RUFF_CMD_RE = re.compile(r"\bruff\s+(?:check|format)\b")
_STYLELINT_CMD_RE = re.compile(r"(?:^|[\s/\\])stylelint(?:\s|$)")
_ESLINT_CMD_RE = re.compile(r"(?:^|[\s/\\])eslint(?:\.js)?(?:\s|$)")
_CONFIG_FLAG_RE = re.compile(r"--config(?:=|\s+)['\"]?([^\s'\"]+)['\"]?")
_PIP_INSTALL_CMD_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:python(?:3(?:\.\d+)?)?\s+-m\s+)?pip(?:3(?:\.\d+)?)?\s+install\b"
)
_PIP_REQUIREMENT_FLAG_RE = re.compile(
    r"(?:^|\s)(?:-r(?:\s+|=)?|--requirement(?:=|\s+))['\"]?([^\s'\"\\;|&]+)['\"]?"
)
_NPM_CI_PREFIX_RE = re.compile(
    r"\bnpm\s+ci\b[^\n;|&]*?--prefix(?:=|\s+)['\"]?([^\s'\"\\;|&]+)['\"]?"
)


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


def _strip_yaml_quotes(value: str) -> str:
    stripped = value.strip()
    if (stripped.startswith("'") and stripped.endswith("'") and len(stripped) >= 2) or (
        stripped.startswith('"') and stripped.endswith('"') and len(stripped) >= 2
    ):
        return stripped[1:-1]
    return stripped


def _resolve_workflow_rel_path(raw_path: str, working_dir: Optional[str]) -> str:
    norm = normalize_repo_path(raw_path)
    if not norm:
        return ""
    if working_dir:
        wd = normalize_repo_path(working_dir).rstrip("/")
        if wd and not norm.startswith(f"{wd}/") and norm != wd:
            norm = normalize_repo_path(f"{wd}/{norm}")
    return norm


def extract_workflow_run_blocks_with_cwd(
    workflow_text: str,
) -> List[Tuple[str, Optional[str]]]:
    """Extract `run:` blocks paired with their step-level `working-directory:` if any."""
    blocks: List[Tuple[str, Optional[str]]] = []
    lines = workflow_text.splitlines()
    i = 0
    n = len(lines)
    step_indent: Optional[int] = None
    step_working_dir: Optional[str] = None
    pending_run_indices: List[int] = []

    while i < n:
        line = lines[i]
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue

        indent = len(line) - len(stripped)
        step_match = _STEP_ITEM_RE.match(line)
        if step_match:
            item_indent = len(step_match.group(1))
            if step_indent is None or item_indent <= step_indent:
                step_indent = item_indent
                step_working_dir = None
                pending_run_indices = []
        elif step_indent is not None and indent <= step_indent:
            step_indent = None
            step_working_dir = None
            pending_run_indices = []

        wd_match = _WORKING_DIR_KEY_RE.match(line)
        if wd_match:
            wd_raw = wd_match.group(2).split(" #", 1)[0]
            step_working_dir = normalize_repo_path(_strip_yaml_quotes(wd_raw)) or None
            if step_working_dir and pending_run_indices:
                for idx in pending_run_indices:
                    blk, existing_wd = blocks[idx]
                    if existing_wd is None:
                        blocks[idx] = (blk, step_working_dir)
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
            blocks.append(("\n".join(block_lines), step_working_dir))
            pending_run_indices.append(len(blocks) - 1)
        else:
            blocks.append((_strip_yaml_quotes(rhs), step_working_dir))
            pending_run_indices.append(len(blocks) - 1)
            i += 1
    return blocks


def extract_workflow_run_blocks(workflow_text: str) -> List[str]:
    """Extract single-line and multi-line `run:` command blocks from a GitHub Actions YAML file."""
    return [block for block, _ in extract_workflow_run_blocks_with_cwd(workflow_text)]


def _join_shell_continuations(block: str) -> List[str]:
    """Join backslash-continued shell lines within a workflow `run:` block."""
    joined: List[str] = []
    buf: List[str] = []
    for raw_line in block.splitlines():
        trimmed = raw_line.strip()
        if not trimmed or trimmed.startswith("#"):
            if buf:
                joined.append(" ".join(buf))
                buf = []
            continue
        if trimmed.endswith("\\"):
            buf.append(trimmed[:-1].rstrip())
        else:
            if buf:
                buf.append(trimmed)
                joined.append(" ".join(buf))
                buf = []
            else:
                joined.append(trimmed)
    if buf:
        joined.append(" ".join(buf))
    return joined


def extract_workflow_gate_references(workflow_text: str) -> set[str]:
    """Extract invoked local gate scripts, lint configs, and CI lockfiles from workflow `run:` blocks."""
    refs: set[str] = set()
    for block, working_dir in extract_workflow_run_blocks_with_cwd(workflow_text):
        for trimmed in _join_shell_continuations(block):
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
            if _PIP_INSTALL_CMD_RE.search(trimmed):
                for req_match in _PIP_REQUIREMENT_FLAG_RE.finditer(trimmed):
                    req_path = _resolve_workflow_rel_path(
                        req_match.group(1), working_dir
                    )
                    if req_path:
                        refs.add(req_path)

            for npm_match in _NPM_CI_PREFIX_RE.finditer(trimmed):
                prefix_dir = _resolve_workflow_rel_path(
                    npm_match.group(1), working_dir
                ).rstrip("/")
                if prefix_dir:
                    refs.add(f"{prefix_dir}/package.json")
                    refs.add(f"{prefix_dir}/package-lock.json")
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


def _resolve_module_parts_in_tracked(
    parts: Tuple[str, ...],
    tracked_set: set[str],
) -> List[str]:
    if not parts:
        return []
    joined = "/".join(parts)
    hits: List[str] = []
    mod_file = f"{joined}.py"
    pkg_init = f"{joined}/__init__.py"
    if mod_file in tracked_set:
        hits.append(mod_file)
    if pkg_init in tracked_set:
        hits.append(pkg_init)
    return hits


_AST_IMPORT_CACHE: Dict[
    Tuple[str, int, int],
    Tuple[
        Tuple[Tuple[str, ...], ...],
        Tuple[Tuple[int, Tuple[str, ...], Tuple[str, ...]], ...],
        Optional[str],
    ],
] = {}


def _extract_raw_ast_imports(
    norm_self: str,
    source_text: str,
) -> Tuple[
    Tuple[Tuple[str, ...], ...],
    Tuple[Tuple[int, Tuple[str, ...], Tuple[str, ...]], ...],
    Optional[str],
]:
    try:
        tree = ast.parse(source_text, filename=norm_self)
    except (SyntaxError, ValueError) as exc:
        return (), (), f"AST parse failed for {norm_self}: {exc}"

    imports: List[Tuple[str, ...]] = []
    from_imports: List[Tuple[int, Tuple[str, ...], Tuple[str, ...]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod_parts = tuple(p for p in alias.name.split(".") if p)
                if mod_parts:
                    imports.append(mod_parts)
        elif isinstance(node, ast.ImportFrom):
            level = node.level or 0
            mod_parts = (
                tuple(p for p in node.module.split(".") if p) if node.module else ()
            )
            names = tuple(alias.name for alias in node.names)
            from_imports.append((level, mod_parts, names))
    return tuple(imports), tuple(from_imports), None


def _resolve_raw_ast_imports(
    norm_self: str,
    raw_imports: Tuple[Tuple[str, ...], ...],
    raw_from_imports: Tuple[Tuple[int, Tuple[str, ...], Tuple[str, ...]], ...],
    tracked_set: set[str],
) -> List[str]:
    parent = PurePosixPath(norm_self).parent
    parent_parts: Tuple[str, ...] = () if str(parent) == "." else parent.parts
    fallback_bases: List[Tuple[str, ...]] = [(), parent_parts]
    if parent_parts and parent_parts[0] == "tools":
        fallback_bases.extend([("research",), ("research", "tests")])
    unique_bases: List[Tuple[str, ...]] = []
    for base in fallback_bases:
        if base not in unique_bases:
            unique_bases.append(base)

    resolved: set[str] = set()
    stdlib_names = sys.stdlib_module_names

    for mod_parts in raw_imports:
        if not mod_parts or mod_parts[0] in stdlib_names:
            continue
        for base in unique_bases:
            matched = False
            for k in range(len(mod_parts), 0, -1):
                hits = _resolve_module_parts_in_tracked(
                    base + mod_parts[:k], tracked_set
                )
                if hits:
                    resolved.update(hits)
                    matched = True
                    break
            if matched:
                break

    for level, mod_parts, names in raw_from_imports:
        if level > 0:
            up = level - 1
            if up <= len(parent_parts):
                base = parent_parts[: len(parent_parts) - up]
                for alias_name in names:
                    if alias_name != "*":
                        resolved.update(
                            _resolve_module_parts_in_tracked(
                                base + mod_parts + (alias_name,), tracked_set
                            )
                        )
                if mod_parts:
                    resolved.update(
                        _resolve_module_parts_in_tracked(base + mod_parts, tracked_set)
                    )
        else:
            if mod_parts and mod_parts[0] in stdlib_names:
                continue
            for base in unique_bases:
                found_for_base = False
                for alias_name in names:
                    if alias_name != "*":
                        hits = _resolve_module_parts_in_tracked(
                            base + mod_parts + (alias_name,), tracked_set
                        )
                        if hits:
                            resolved.update(hits)
                            found_for_base = True
                if mod_parts:
                    hits = _resolve_module_parts_in_tracked(
                        base + mod_parts, tracked_set
                    )
                    if hits:
                        resolved.update(hits)
                        found_for_base = True
                if found_for_base:
                    break

    resolved.discard(norm_self)
    return sorted(resolved)


def extract_local_python_imports(
    py_rel_path: str,
    source_text: str,
    tracked_set: set[str],
) -> Tuple[List[str], Optional[str]]:
    """Parse Python AST without executing code and return resolved local tracked imports.

    Handles package-relative imports (`from .hash_utils import sha256_file`),
    sibling imports (`from hash_utils import sha256_file`), and repo-root imports
    (`from research.ed25519_ref import verify`). Fails closed on SyntaxError/ValueError.
    """
    norm_self = normalize_repo_path(py_rel_path)
    raw_imports, raw_from_imports, parse_err = _extract_raw_ast_imports(
        norm_self, source_text
    )
    if parse_err is not None:
        return [], parse_err
    return (
        _resolve_raw_ast_imports(norm_self, raw_imports, raw_from_imports, tracked_set),
        None,
    )


def audit_import_closure(
    rules: Sequence[CodeownersRule],
    tracked_set: set[str],
    *,
    protected_trust_root_files: Sequence[str],
    core_domains: Sequence[Tuple[str, Sequence[str]]],
    required_owner: str = REQUIRED_OWNER,
    repo_root: Path = REPO_ROOT,
    python_sources: Optional[Dict[str, str]] = None,
    trust_root_exemptions: Dict[str, str] = TRUST_ROOT_IMPORT_EXEMPTIONS,
    core_boundary_exemptions: Dict[str, str] = CORE_BOUNDARY_IMPORT_EXEMPTIONS,
) -> Tuple[
    int,
    int,
    Dict[str, List[str]],
    int,
    int,
    Dict[str, List[str]],
    List[str],
]:
    """Audit transitive local Python imports of trust-root and core-boundary files.

    Returns:
      (trust_root_imports_total, trust_root_imports_protected,
       unprotected_trust_root_imports, core_imports_total, core_imports_owned,
       unowned_transitive_imports, ast_parse_errors)
    """
    source_overrides = (
        {normalize_repo_path(k): v for k, v in python_sources.items()}
        if python_sources
        else {}
    )
    tr_exempt = {normalize_repo_path(p) for p in trust_root_exemptions}
    core_exempt = {normalize_repo_path(p) for p in core_boundary_exemptions}

    parse_cache: Dict[str, Tuple[List[str], Optional[str]]] = {}
    ast_errors: List[str] = []
    seen_ast_errors: set[str] = set()

    def _get_imports(py_path: str) -> List[str]:
        if py_path in parse_cache:
            return parse_cache[py_path][0]
        if py_path in source_overrides:
            imports, parse_err = extract_local_python_imports(
                py_path, source_overrides[py_path], tracked_set
            )
        else:
            full_path = repo_root / py_path
            try:
                st = full_path.stat()
                cache_key = (str(full_path), st.st_mtime_ns, st.st_size)
                cached = _AST_IMPORT_CACHE.get(cache_key)
                if cached is None:
                    source_text = full_path.read_text(encoding="utf-8")
                    cached = _extract_raw_ast_imports(py_path, source_text)
                    _AST_IMPORT_CACHE[cache_key] = cached
                raw_imports, raw_from_imports, parse_err = cached
                imports = (
                    []
                    if parse_err is not None
                    else _resolve_raw_ast_imports(
                        py_path, raw_imports, raw_from_imports, tracked_set
                    )
                )
            except (OSError, UnicodeDecodeError) as exc:
                err = (
                    f"Failed to read Python file {py_path} for AST import audit: {exc}"
                )
                parse_cache[py_path] = ([], err)
                if err not in seen_ast_errors:
                    seen_ast_errors.add(err)
                    ast_errors.append(err)
                return []
        parse_cache[py_path] = (imports, parse_err)
        if parse_err is not None and parse_err not in seen_ast_errors:
            seen_ast_errors.add(parse_err)
            ast_errors.append(parse_err)
        return imports

    # 1. Trust-root Python transitive import closure
    trust_root_seeds = sorted(
        {
            normalize_repo_path(p)
            for p in protected_trust_root_files
            if normalize_repo_path(p).endswith(".py")
            and normalize_repo_path(p) in tracked_set
        }
    )
    tr_visited: set[str] = set()
    tr_queue: List[str] = list(trust_root_seeds)
    tr_imported_by: Dict[str, set[str]] = {}
    unowned_by: Dict[str, set[str]] = {}

    while tr_queue:
        cur = tr_queue.pop(0)
        if cur in tr_visited:
            continue
        tr_visited.add(cur)
        for imp in _get_imports(cur):
            if imp in tr_exempt:
                if imp not in core_exempt and required_owner not in resolve_owners(
                    rules, imp
                ):
                    unowned_by.setdefault(imp, set()).add(cur)
                continue
            tr_imported_by.setdefault(imp, set()).add(cur)
            if imp not in tr_visited:
                tr_queue.append(imp)

    unprotected_tr: Dict[str, List[str]] = {}
    tr_protected_count = 0
    for imp, importers in sorted(tr_imported_by.items()):
        if is_protected_trust_root_path(
            imp, protected_files=protected_trust_root_files
        ):
            tr_protected_count += 1
        else:
            unprotected_tr[imp] = sorted(importers)
        if required_owner not in resolve_owners(rules, imp):
            unowned_by.setdefault(imp, set()).update(importers)

    # 2. Core security-boundary Python transitive import closure
    core_seeds = sorted(
        {
            normalize_repo_path(p)
            for _, domain_paths in core_domains
            for p in domain_paths
            if normalize_repo_path(p).endswith(".py")
            and normalize_repo_path(p) in tracked_set
        }
    )
    core_visited: set[str] = set()
    core_queue: List[str] = list(core_seeds)
    core_imported_by: Dict[str, set[str]] = {}

    while core_queue:
        cur = core_queue.pop(0)
        if cur in core_visited:
            continue
        core_visited.add(cur)
        for imp in _get_imports(cur):
            if imp in core_exempt:
                continue
            core_imported_by.setdefault(imp, set()).add(cur)
            if imp not in core_visited:
                core_queue.append(imp)

    core_owned_count = 0
    for imp, importers in sorted(core_imported_by.items()):
        if required_owner in resolve_owners(rules, imp):
            core_owned_count += 1
        else:
            unowned_by.setdefault(imp, set()).update(importers)

    unowned_transitive = {
        imp: sorted(importers) for imp, importers in sorted(unowned_by.items())
    }
    return (
        len(tr_imported_by),
        tr_protected_count,
        unprotected_tr,
        len(core_imported_by),
        core_owned_count,
        unowned_transitive,
        ast_errors,
    )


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
    repo_root: Path = REPO_ROOT,
    python_sources: Optional[Dict[str, str]] = None,
    check_import_closure: bool = True,
    trust_root_import_exemptions: Dict[str, str] = TRUST_ROOT_IMPORT_EXEMPTIONS,
    core_boundary_import_exemptions: Dict[str, str] = CORE_BOUNDARY_IMPORT_EXEMPTIONS,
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

    # 8. Fail-closed Python AST transitive local-import closure audit.
    trust_root_imports_total = 0
    trust_root_imports_protected = 0
    unprotected_trust_root_imports: Dict[str, List[str]] = {}
    core_imports_total = 0
    core_imports_owned = 0
    unowned_transitive_imports: Dict[str, List[str]] = {}
    ast_parse_errors: List[str] = []
    if check_import_closure:
        (
            trust_root_imports_total,
            trust_root_imports_protected,
            unprotected_trust_root_imports,
            core_imports_total,
            core_imports_owned,
            unowned_transitive_imports,
            ast_parse_errors,
        ) = audit_import_closure(
            rules,
            tracked_set,
            protected_trust_root_files=protected_trust_root_files,
            core_domains=core_domains,
            required_owner=required_owner,
            repo_root=repo_root,
            python_sources=python_sources,
            trust_root_exemptions=trust_root_import_exemptions,
            core_boundary_exemptions=core_boundary_import_exemptions,
        )
        for parse_err in ast_parse_errors:
            errors.append(f"AST import-closure audit failed closed: {parse_err}")
        if unprotected_trust_root_imports:
            details = ", ".join(
                f"{imp} (imported by: {', '.join(importers)})"
                for imp, importers in sorted(unprotected_trust_root_imports.items())
            )
            errors.append(
                "Unprotected transitive local Python import(s) of PROTECTED_TRUST_ROOT_FILES: "
                f"{details}. Add them to PROTECTED_TRUST_ROOT_FILES in tools/check_trust_root.py, "
                ".github/CODEOWNERS, and .pre-commit-config.yaml (or document an exemption in "
                "TRUST_ROOT_IMPORT_EXEMPTIONS)."
            )
        if unowned_transitive_imports:
            details = ", ".join(
                f"{imp} (imported by: {', '.join(importers)})"
                for imp, importers in sorted(unowned_transitive_imports.items())
            )
            errors.append(
                f"Unowned transitive local Python import(s) lacking {required_owner} in "
                f".github/CODEOWNERS: {details}. Add them to .github/CODEOWNERS (or document "
                "a non-boundary exemption in CORE_BOUNDARY_IMPORT_EXEMPTIONS)."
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
        trust_root_imports_total=trust_root_imports_total,
        trust_root_imports_protected=trust_root_imports_protected,
        unprotected_trust_root_imports=unprotected_trust_root_imports,
        core_imports_total=core_imports_total,
        core_imports_owned=core_imports_owned,
        unowned_transitive_imports=unowned_transitive_imports,
        ast_parse_errors=ast_parse_errors,
    )


def format_markdown_summary(report: ParityReport) -> str:
    lines: List[str] = [
        "## CODEOWNERS Security-Boundary Parity Gate",
        "",
        f"- **Status:** {'PASS' if report.passed else 'FAIL'}",
        f"- **Core security-boundary files covered:** {report.core_covered}/{report.core_total}",
        f"- **Core Domains 1-6 reverse TRIGGER_RULES parity:** {report.reverse_trigger_covered}/{report.reverse_trigger_total}",
        f"- **TRIGGER_RULES tracked files covered:** {report.trigger_covered}/{report.trigger_total}",
        f"- **Workflow gate scripts/configs/lockfiles protected:** {report.workflow_gates_protected}/{report.workflow_gates_total}",
        f"- **Pre-commit trust-root entries matched:** {report.pre_commit_trust_root_matched}/{report.pre_commit_trust_root_total}",
        f"- **Trust-root transitive imports protected:** {report.trust_root_imports_protected}/{report.trust_root_imports_total}",
        f"- **Core-boundary transitive imports owned:** {report.core_imports_owned}/{report.core_imports_total}",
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
        f"Workflow gate scripts/lockfiles : {report.workflow_gates_protected}/{report.workflow_gates_total}"
    )
    print(
        f"Pre-commit trust-root entries   : {report.pre_commit_trust_root_matched}/{report.pre_commit_trust_root_total}"
    )
    print(
        f"Trust-root transitive imports   : {report.trust_root_imports_protected}/{report.trust_root_imports_total}"
    )
    print(
        f"Core-boundary transitive imports: {report.core_imports_owned}/{report.core_imports_total}"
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

    if report.unprotected_trust_root_imports:
        print("")
        print("Unprotected transitive trust-root Python imports:")
        for imp, importers in sorted(report.unprotected_trust_root_imports.items()):
            print(f"  - {imp} (imported by: {', '.join(importers)})")

    if report.unowned_transitive_imports:
        print("")
        print("Unowned transitive local Python imports:")
        for imp, importers in sorted(report.unowned_transitive_imports.items()):
            print(f"  - {imp} (imported by: {', '.join(importers)})")

    if report.ast_parse_errors:
        print("")
        print("AST import-closure parse errors:")
        for err in report.ast_parse_errors:
            print(f"  - {err}")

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
    parser.add_argument(
        "--pr-labels",
        default=None,
        help=(
            "Comma-separated PR label names (overrides PR_LABELS env var; "
            f"used to check '{REQUIRED_APPROVAL_LABEL}' for authorized base-ref path removals)."
        ),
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
        head_protected_files, head_required_codeowners_paths = (
            load_head_trust_root_paths(repo_root)
        )
        pr_labels = check_trust_root.parse_pr_labels(pr_labels_arg=args.pr_labels)
        validated_protected_files, validated_required_codeowners_paths = (
            validate_monotonic_trust_root_paths(
                head_protected_files,
                head_required_codeowners_paths,
                pr_labels=pr_labels,
            )
        )
        required_governance_paths = build_required_governance_paths(
            validated_required_codeowners_paths,
            validated_protected_files,
        )
        core_domains = build_core_security_boundary_domains(required_governance_paths)
        report = evaluate_parity(
            codeowners_text,
            tracked_files,
            required_owner=args.owner,
            core_domains=core_domains,
            required_governance_paths=required_governance_paths,
            workflow_contents=workflow_contents,
            protected_trust_root_files=validated_protected_files,
            pre_commit_text=pre_commit_text,
            repo_root=repo_root,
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
