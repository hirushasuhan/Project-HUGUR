#!/usr/bin/env python3
"""Path-mapped Threat-Model Sync PR Gate for HUGUR AI (PAI).

Enforces AGENTS.md Section 1 by checking whether changed paths cross a security
or trust boundary and requiring substantive updates plus synchronized header
dates across all three threat-model documents:
  - docs/TRUST_BOUNDARY_DIAGRAM.md
  - docs/STRIDE_THREAT_MODEL.md
  - docs/THREAT_MODEL.md

Supports an auditable exemption path via `Threat-Model-Exempt: <reason>` in the
pull request body (optionally paired with the `threat-model-exempt` label).
Fails closed (exit code 1) if git diff fails, if the base ref is missing, if
required threat documents are missing or have stale/mismatched sync dates, or
if an exemption is requested with an empty reason.

Uses Python 3.12 standard library modules only.
"""

from __future__ import annotations

import argparse
import dataclasses
import fnmatch
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

REQUIRED_THREAT_DOCS: Tuple[str, ...] = (
    "docs/TRUST_BOUNDARY_DIAGRAM.md",
    "docs/STRIDE_THREAT_MODEL.md",
    "docs/THREAT_MODEL.md",
)

# Header line index (1-based) where each document records its sync/update date.
THREAT_DOC_HEADER_LINES: Dict[str, int] = {
    "docs/TRUST_BOUNDARY_DIAGRAM.md": 3,
    "docs/STRIDE_THREAT_MODEL.md": 3,
    "docs/THREAT_MODEL.md": 1,
}

# Declarative rule map covering all six trigger categories in AGENTS.md:L14-L20.
TRIGGER_RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    (
        "Desktop API / UI",
        (
            "desktop/bridge_server.py",
            "desktop/bridge/*",
            "desktop/workspace_guard.py",
            "desktop/attachment_vault.py",
            "desktop/linux_portal.py",
            "desktop/platform_ops.py",
            "desktop/asset_manifest.py",
            "desktop/desktop_launcher.py",
            "desktop/scripts/validate_tauri_config.py",
            "desktop/ui/index.html",
            "desktop/ui/app.js",
            "desktop/ui/csp_sanitizer.js",
            "desktop/ui/openui_host.js",
            "desktop/ui/mcp_app_host.js",
            "desktop/ui/markdown_core.js",
            "desktop/ui/markdown_worker.js",
            "desktop/ui/rich_render.js",
            "desktop/ui/sse_stream.js",
            "desktop/ui/modules/main.js",
            "desktop/ui/modules/compat/*",
            "desktop/ui/modules/client/*",
            "desktop/ui/modules/security/*",
            "desktop/ui/modules/settings/preflight_runtime.js",
            "desktop/ui/modules/settings/updater_controller.js",
            "desktop/src-tauri/*",
            "desktop/bin/*",
            "desktop/openui_bundle/*",
            "desktop/rich_bundle/*",
        ),
    ),
    (
        "CLI & Agent Commands",
        (
            "research/hugur.py",
            "research/pai.py",
            "research/_pai_pkg/*",
            "research/_shell_pkg/*",
            "research/_multi_agent_pkg/*",
            "research/_bridge_pkg/*",
            "research/_facade_utils.py",
            "research/answer_profiles.py",
            "research/thinking_engine.py",
            "research/shell.py",
            "research/main.py",
            "research/agent_core.py",
            "research/pai_core_bridge.py",
            "research/pai_core_ext.py",
            "research/conformance.py",
            "research/_conformance_pkg/*",
            "research/router.py",
            "research/reasoner.py",
            "research/reasoning_engine.py",
            "research/council.py",
            "research/multi_agent.py",
            "core/Cargo.toml",
            "core/Cargo.lock",
            "core/pai_core_ext/Cargo.toml",
            "core/src/cli.rs",
            "core/src/conformance.rs",
            "core/src/bin/hugur-core.rs",
            "core/src/bin/pai-core.rs",
            "core/pai_core_ext/src/lib.rs",
            "core/src/bridge.rs",
            "core/src/lib.rs",
            "core/src/tier.rs",
        ),
    ),
    (
        "Network & External Integrations",
        (
            "research/cloud_ai.py",
            "research/_cloud_ai_pkg/*",
            "research/internet_service.py",
            "research/web_search_builtin.py",
            "research/search_providers.py",
            "research/harness_benchmark.py",
            "research/network_pipeline.py",
            "research/graphql_agent.py",
            "research/net_guard.py",
            "research/outbound_policy.py",
            "research/raw_http.py",
            "research/data_verifier.py",
            "research/ingest.py",
            "research/safe_xml.py",
            "research/model_hub.py",
            "research/_model_hub_pkg/*",
            "research/github_tools.py",
            "research/fact_checker.py",
            "research/quota_engine.py",
            "core/src/url_policy.rs",
            "core/src/ingest.rs",
            "core/src/ingest/*",
        ),
    ),
    (
        "Tools, MCP & Automation",
        (
            "research/mcp_client.py",
            "research/mcp_hub.py",
            "research/_mcp_hub_pkg/*",
            "research/mcp_apps_host.py",
            "research/mcp_stdio_server.py",
            "research/windows_mcp_server.py",
            "research/crash_reasoning_mcp.py",
            "research/capabilities.py",
            "research/automation.py",
            "research/antigravity_driver.py",
            "research/openui_tools.py",
            "research/openui_catalog.py",
            "research/openui_spec.json",
            "research/pc_diagnostics.py",
            "research/terminal_executor.py",
            "research/hardware_telemetry.py",
            "research/hardware_deep_probe.py",
            "research/plugin_manager.py",
            "research/plugin_runtime.py",
            "research/plugin_paths.py",
            "research/plugin_search_terms.py",
            "research/skill_imports.py",
            "research/skill_optimization.py",
            "research/skill_learner.py",
            "research/_skill_learner_pkg/*",
            "research/agency_registry.py",
            "research/agency_agents_catalog.json",
            "research/ecc_skills_catalog.json",
            "research/ecc_commands_catalog.json",
            "research/desktop_control.py",
            "research/desktop_orchestrator.py",
            "research/desktop_verifier.py",
            "research/webapp_verifier.py",
        ),
    ),
    (
        "Execution & Sandboxes",
        (
            "research/ast_guard.py",
            "research/ast_chassis_verifier.py",
            "research/sandbox.py",
            "research/sandbox_win32.py",
            "research/sandbox_linux.py",
            "research/sandbox_policy.py",
            "research/linux_binary_resolver.py",
            "research/safe_code_runner.py",
            "research/subprocess_win32.py",
            "research/verify_loop.py",
            "research/_verify_loop_pkg/*",
            "research/eval_harness.py",
            "research/code_synthesizer.py",
            "core/src/verify_loop.rs",
            "core/src/verify_loop/*",
            "core/src/win32.rs",
        ),
    ),
    (
        "Local Storage, Secrets & Updates",
        (
            "research/auto_memory.py",
            "research/cowork.py",
            "research/config.py",
            "research/credential_store.py",
            "research/secure_buffer.py",
            "research/service_manager.py",
            "research/authenticode_verifier.py",
            "research/nvidia_signatures.py",
            "research/nvidia_agent_root.pem",
            "research/gguf_utils.py",
            "research/sidecar_memory_hooks.py",
            "research/local_knowledge.py",
            "research/local_rag.py",
            "research/_local_rag_pkg/*",
            "research/thought_graph.py",
            "research/office_control_plane.py",
            "research/conversation_dag.py",
            "research/_conversation_dag_pkg/*",
            "research/memory_reflector.py",
            "research/finetune_studio.py",
            "research/ephemeral_policy.py",
            "research/model_resource_manager.py",
            "research/memory_optimizer.py",
            "research/memory_probe.py",
            "research/model_family_spec.py",
            "research/model_profiles.json",
            "research/local_sidecars.py",
            "research/_local_sidecars_pkg/*",
            "research/sidecar_installer.py",
            "research/model_hub.py",
            "research/_model_hub_pkg/*",
            "research/trust.json",
            "research/ed25519_ref.py",
            "research/updater.py",
            "research/atomic_io.py",
            "research/hash_utils.py",
            "research/sign_release.py",
            "research/pai_setup.py",
            "research/_pai_setup_pkg/*",
            "core/src/updater.rs",
            "core/src/ed25519.rs",
            "core/src/bin/pai_launcher.rs",
            "core/src/sha256.rs",
            "core/build.rs",
            "desktop/apply_pending_update.py",
            "desktop/asset_manifest.py",
            "packaging/*",
            "tools/package_release.py",
            "tools/verify_release_archive.py",
            "tools/finalize_signed_release.py",
            "tools/sign_exact_manifest.py",
            "tools/publish_release.py",
            "tools/make_catalog_input.py",
            "tools/update_installed_desktop_pai.py",
            "tools/create_desktop_shortcut.py",
            "tools/sign_catalog.py",
        ),
    ),
)

# Non-boundary paths excluded even when located under a matched prefix.
EXCLUDED_PATTERNS: Tuple[str, ...] = (
    "research/tests/*",
    "tests/*",
    "tools/tests/*",
    "desktop/ui/style.css",
    "desktop/ui/*.css",
    "desktop/ui/styles/*",
    "docs/*",
    ".github/*",
)

EXEMPT_LABEL = "threat-model-exempt"
DEPENDABOT_ACTOR_LOGINS = frozenset({"dependabot[bot]", "app/dependabot"})
DEPENDABOT_LOCKFILE_BASENAMES = frozenset(
    {
        "Cargo.lock",
        "Cargo.toml",
        "package-lock.json",
        "package.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "pyproject.toml",
        "requirements.txt",
        "requirements-ci.txt",
        "requirements-mypy.txt",
        "requirements-playwright.txt",
        "requirements-ruff.txt",
    }
)
EXEMPT_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s+)?Threat-Model-Exempt\s*:(.*)$",
    re.IGNORECASE | re.MULTILINE,
)
SYNC_DATE_RE = re.compile(r"(?:synced|updated)\s+(\d{4}-\d{2}-\d{2})", re.IGNORECASE)
PLACEHOLDER_REASONS = frozenset(
    {"<reason>", "reason", "tbd", "todo", "n/a", "none", "-"}
)


@dataclasses.dataclass(frozen=True)
class ExemptionResult:
    requested: bool
    valid: bool
    reason: str
    source: str
    error: Optional[str] = None


@dataclasses.dataclass(frozen=True)
class GateResult:
    passed: bool
    triggered_files: Dict[str, List[str]]
    missing_docs: List[str]
    non_substantive_docs: List[str]
    header_dates: Dict[str, Optional[str]]
    exemption: Optional[ExemptionResult]
    errors: List[str]


def normalize_path(path: str) -> str:
    """Normalize a repository-relative path to POSIX forward slashes."""
    normalized = path.strip().replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def is_excluded_path(path: str) -> bool:
    """Return True if path is explicitly excluded from boundary triggers."""
    norm = normalize_path(path)
    return any(fnmatch.fnmatch(norm, pattern) for pattern in EXCLUDED_PATTERNS)


def match_trigger_categories(path: str) -> List[str]:
    """Return all trigger category names matched by a changed file path."""
    norm = normalize_path(path)
    if not norm or is_excluded_path(norm):
        return []
    categories: List[str] = []
    for category, patterns in TRIGGER_RULES:
        if any(fnmatch.fnmatch(norm, pattern) for pattern in patterns):
            categories.append(category)
    return categories


def find_triggered_files(changed_files: Iterable[str]) -> Dict[str, List[str]]:
    """Map each boundary-triggering file to its matched trigger categories."""
    triggered: Dict[str, List[str]] = {}
    for raw_path in changed_files:
        norm = normalize_path(raw_path)
        if not norm:
            continue
        cats = match_trigger_categories(norm)
        if cats:
            triggered[norm] = cats
    return triggered


def is_dependabot_lockfile_path(path: str) -> bool:
    """Return True if path is strictly a package manifest or lockfile."""
    norm = normalize_path(path)
    if not norm or norm.endswith("/"):
        return False
    basename = norm.rsplit("/", 1)[-1]
    return basename in DEPENDABOT_LOCKFILE_BASENAMES


def parse_exemption(
    pr_body: Optional[str] = None,
    pr_labels: Optional[Sequence[str]] = None,
    explicit_reason: Optional[str] = None,
    *,
    pr_author: Optional[str] = None,
    changed_files: Optional[Sequence[str]] = None,
) -> ExemptionResult:
    """Parse exemption declarations from PR body, PR labels, or explicit CLI flag.

    Requires a non-empty, non-placeholder reason whenever an exemption is requested.
    """
    labels_lower = {lbl.strip().lower() for lbl in (pr_labels or []) if lbl.strip()}
    has_label = EXEMPT_LABEL in labels_lower

    body_matches = list(EXEMPT_LINE_RE.finditer(pr_body or ""))
    has_body_marker = len(body_matches) > 0
    has_explicit = explicit_reason is not None

    if not has_label and not has_body_marker and not has_explicit:
        return ExemptionResult(requested=False, valid=False, reason="", source="")

    reason = ""
    sources: List[str] = []

    if has_explicit:
        sources.append("--exempt-reason")
        reason = (explicit_reason or "").strip()

    if has_body_marker:
        sources.append("PR body (Threat-Model-Exempt)")
        if not reason:
            # Prefer the last non-empty marker if multiple exist, else empty.
            for m in body_matches:
                candidate = m.group(1).strip()
                if candidate:
                    reason = candidate

    if has_label:
        sources.append(f"PR label ({EXEMPT_LABEL})")

    source_str = " + ".join(sources)

    if not reason:
        author_lower = (pr_author or "").strip().lower()
        normalized_changed = [
            normalize_path(f) for f in (changed_files or []) if normalize_path(f)
        ]
        if (
            has_label
            and author_lower in DEPENDABOT_ACTOR_LOGINS
            and bool(normalized_changed)
            and all(is_dependabot_lockfile_path(f) for f in normalized_changed)
        ):
            return ExemptionResult(
                requested=True,
                valid=True,
                reason=(
                    "Dependabot lockfile/manifest bump "
                    "(PR label threat-model-exempt retained across rebase body rewrite)"
                ),
                source=source_str,
            )
        return ExemptionResult(
            requested=True,
            valid=False,
            reason="",
            source=source_str,
            error=(
                "Exemption was requested via "
                f"{source_str}, but no non-empty reason was provided. "
                "Add `Threat-Model-Exempt: <reason>` to the pull request description."
            ),
        )

    if reason.lower() in PLACEHOLDER_REASONS:
        return ExemptionResult(
            requested=True,
            valid=False,
            reason=reason,
            source=source_str,
            error=(
                f"Exemption reason '{reason}' is a placeholder. "
                "Provide a concrete justification explaining why no security boundary changed."
            ),
        )

    return ExemptionResult(
        requested=True,
        valid=True,
        reason=reason,
        source=source_str,
    )


def load_github_event_metadata(event_path: Path) -> Tuple[str, List[str]]:
    """Read pull_request.body and pull_request.labels from a GitHub Actions event JSON."""
    data = json.loads(event_path.read_text(encoding="utf-8"))
    pr = data.get("pull_request") or {}
    body = pr.get("body") or ""
    raw_labels = pr.get("labels") or []
    labels: List[str] = []
    for item in raw_labels:
        if isinstance(item, dict) and item.get("name"):
            labels.append(str(item["name"]))
        elif isinstance(item, str) and item.strip():
            labels.append(item.strip())
    return body, labels


def load_github_event_author(event_path: Path) -> str:
    """Read pull_request.user.login from a GitHub Actions event JSON."""
    data = json.loads(event_path.read_text(encoding="utf-8"))
    pr = data.get("pull_request") or {}
    user = pr.get("user") or {}
    return str(user.get("login") or "").strip()


def run_git(repo_root: Path, args: Sequence[str]) -> str:
    """Run a git command in repo_root and return stdout; raise RuntimeError on failure."""
    proc = subprocess.run(
        ["git", *args],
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
        raise RuntimeError(f"git {' '.join(args)} failed: {detail}")
    return proc.stdout


def get_changed_files_from_git(repo_root: Path, base: str, head: str) -> List[str]:
    """Return normalized file paths from `git diff --name-only <base>...<head>`."""
    if not base or not base.strip():
        raise RuntimeError("Missing required base ref for git diff.")
    # Verify both refs exist before diffing so missing refs fail closed cleanly.
    run_git(repo_root, ["rev-parse", "--verify", f"{base}^{{commit}}"])
    run_git(repo_root, ["rev-parse", "--verify", f"{head}^{{commit}}"])
    out = run_git(repo_root, ["diff", "--name-only", f"{base}...{head}"])
    return [normalize_path(line) for line in out.splitlines() if line.strip()]


def has_substantive_diff(repo_root: Path, base: str, head: str, doc_path: str) -> bool:
    """Return True if doc_path has at least one non-whitespace added/removed line."""
    diff_text = run_git(
        repo_root,
        [
            "diff",
            "--ignore-all-space",
            "--unified=0",
            f"{base}...{head}",
            "--",
            doc_path,
        ],
    )
    for line in diff_text.splitlines():
        if line.startswith(("+++", "---", "@@")):
            continue
        if line.startswith(("+", "-")) and line[1:].strip():
            return True
    return False


def extract_header_sync_date(doc_path: str, content: str) -> Optional[str]:
    """Extract YYYY-MM-DD sync/update date from the expected header line of a threat doc."""
    lines = content.splitlines()
    target_line_no = THREAT_DOC_HEADER_LINES.get(normalize_path(doc_path))
    if target_line_no is not None and 1 <= target_line_no <= len(lines):
        match = SYNC_DATE_RE.search(lines[target_line_no - 1])
        if match:
            return match.group(1)
    # Fallback: check the top 5 lines in case header formatting shifts slightly.
    for line in lines[:5]:
        match = SYNC_DATE_RE.search(line)
        if match:
            return match.group(1)
    return None


def read_doc_at_ref(repo_root: Path, ref: str, doc_path: str) -> str:
    """Read a file's contents at the specified git ref."""
    return run_git(repo_root, ["show", f"{ref}:{doc_path}"])


def evaluate_gate(
    changed_files: Sequence[str],
    *,
    repo_root: Optional[Path] = None,
    base: Optional[str] = None,
    head: Optional[str] = None,
    check_git_content: bool = False,
    pr_body: Optional[str] = None,
    pr_labels: Optional[Sequence[str]] = None,
    pr_author: Optional[str] = None,
    explicit_reason: Optional[str] = None,
) -> GateResult:
    """Evaluate the threat-model sync gate against changed files and optional git diffs."""
    normalized_files = [normalize_path(f) for f in changed_files if normalize_path(f)]
    changed_set = set(normalized_files)
    triggered = find_triggered_files(normalized_files)

    if not triggered:
        return GateResult(
            passed=True,
            triggered_files={},
            missing_docs=[],
            non_substantive_docs=[],
            header_dates={},
            exemption=None,
            errors=[],
        )

    exemption = parse_exemption(
        pr_body=pr_body,
        pr_labels=pr_labels,
        explicit_reason=explicit_reason,
        pr_author=pr_author,
        changed_files=normalized_files,
    )
    if exemption.requested:
        if exemption.valid:
            return GateResult(
                passed=True,
                triggered_files=triggered,
                missing_docs=[],
                non_substantive_docs=[],
                header_dates={},
                exemption=exemption,
                errors=[],
            )
        return GateResult(
            passed=False,
            triggered_files=triggered,
            missing_docs=[],
            non_substantive_docs=[],
            header_dates={},
            exemption=exemption,
            errors=[exemption.error or "Invalid exemption request."],
        )

    missing_docs = [doc for doc in REQUIRED_THREAT_DOCS if doc not in changed_set]
    non_substantive_docs: List[str] = []
    header_dates: Dict[str, Optional[str]] = {}
    errors: List[str] = []

    if missing_docs:
        errors.append(
            "Missing required threat-model document update(s): "
            + ", ".join(missing_docs)
        )

    if check_git_content and not missing_docs:
        if repo_root is None or not base or not head:
            raise RuntimeError(
                "Git content verification requires repo_root, base, and head."
            )

        for doc in REQUIRED_THREAT_DOCS:
            if not has_substantive_diff(repo_root, base, head, doc):
                non_substantive_docs.append(doc)

        if non_substantive_docs:
            errors.append(
                "Threat-model document(s) have only whitespace changes (substantive diff required): "
                + ", ".join(non_substantive_docs)
            )

        for doc in REQUIRED_THREAT_DOCS:
            content = read_doc_at_ref(repo_root, head, doc)
            header_dates[doc] = extract_header_sync_date(doc, content)

        missing_date_docs = [doc for doc, dt in header_dates.items() if not dt]
        if missing_date_docs:
            errors.append(
                "Missing header sync date (YYYY-MM-DD) in: "
                + ", ".join(missing_date_docs)
            )
        else:
            unique_dates = set(header_dates.values())
            if len(unique_dates) != 1:
                date_details = ", ".join(
                    f"{doc}={dt}" for doc, dt in header_dates.items()
                )
                errors.append(
                    f"Mismatched threat-model header sync dates ({date_details}). "
                    "Update all three document headers to the same YYYY-MM-DD sync date."
                )

    return GateResult(
        passed=len(errors) == 0,
        triggered_files=triggered,
        missing_docs=missing_docs,
        non_substantive_docs=non_substantive_docs,
        header_dates=header_dates,
        exemption=None,
        errors=errors,
    )


def format_markdown_summary(result: GateResult) -> str:
    """Format a GitHub Actions job summary block in Markdown."""
    lines: List[str] = ["## Threat-Model Sync PR Gate", ""]
    if not result.triggered_files:
        lines.append("**Status:** PASS (no boundary-triggering paths modified)")
        return "\n".join(lines) + "\n"

    if result.exemption and result.exemption.valid:
        lines.append("**Status:** PASS (Audited Exemption Applied)")
        lines.append("")
        lines.append(f"> **Exemption Notice for Reviewers:** {result.exemption.reason}")
        lines.append(f"> **Source:** {result.exemption.source}")
        lines.append("")
    elif result.passed:
        lines.append(
            "**Status:** PASS (all three threat-model documents updated in sync)"
        )
        if result.header_dates:
            synced_date = next(iter(result.header_dates.values()), "")
            if synced_date:
                lines.append(f"- **Header sync date:** `{synced_date}`")
        lines.append("")
    else:
        lines.append("**Status:** FAIL")
        lines.append("")
        for err in result.errors:
            lines.append(f"- {err}")
        lines.append("")

    lines.append("### Triggered Boundary Paths")
    for path, cats in sorted(result.triggered_files.items()):
        lines.append(f"- `{path}` ({', '.join(cats)})")
    lines.append("")

    if not result.passed:
        lines.append("### Remediation")
        lines.append(
            "1. Update all three threat documents with substantive changes and matching header sync dates (`YYYY-MM-DD`):"
        )
        for doc in REQUIRED_THREAT_DOCS:
            line_no = THREAT_DOC_HEADER_LINES[doc]
            lines.append(f"   - `{doc}` (header date on line {line_no})")
        lines.append(
            "2. Or, if this change is a non-boundary refactor, add `Threat-Model-Exempt: <reason>` "
            "to the pull request description (optionally with the `threat-model-exempt` label)."
        )
        lines.append("")

    return "\n".join(lines) + "\n"


def write_summary(summary_path: Optional[Path], markdown: str) -> None:
    """Append Markdown summary to GITHUB_STEP_SUMMARY or --summary-file if configured."""
    if summary_path is None:
        return
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    with open(summary_path, "a", encoding="utf-8") as fh:
        fh.write(markdown)


def print_report(result: GateResult) -> None:
    """Print a concise, actionable console report."""
    print("=" * 80)
    print("HUGUR THREAT-MODEL SYNC PR GATE")
    print("=" * 80)

    if not result.triggered_files:
        print(
            "PASS: No boundary-triggering paths modified. Threat-model update not required."
        )
        return

    print("Boundary-triggering paths detected:")
    for path, cats in sorted(result.triggered_files.items()):
        print(f"  - {path} [{', '.join(cats)}]")

    if result.exemption and result.exemption.valid:
        print("")
        print(f"NOTICE: Audited exemption applied ({result.exemption.source}).")
        print(f"Exemption reason: {result.exemption.reason}")
        if os.environ.get("GITHUB_ACTIONS", "").lower() == "true":
            print(
                f"::notice title=Threat-Model Exemption Applied::"
                f"{result.exemption.reason} ({result.exemption.source})"
            )
        print("PASS: Gate satisfied via audited exemption.")
        return

    if result.passed:
        print("")
        print("PASS: All three threat-model documents are updated.")
        if result.header_dates:
            for doc, dt in result.header_dates.items():
                print(f"  - {doc} (header sync date: {dt})")
        return

    print("")
    print("FAIL: Threat-model sync check failed:")
    for err in result.errors:
        print(f"  - {err}")

    print("")
    print("Remediation:")
    print("  1. Update all three threat-model documents with substantive edits:")
    for doc in REQUIRED_THREAT_DOCS:
        line_no = THREAT_DOC_HEADER_LINES[doc]
        print(f"     - {doc} (keep header sync date on line {line_no} aligned)")
    print(
        "  2. Or, if no security boundary changed, add `Threat-Model-Exempt: <reason>` "
        "to the PR description (or apply the `threat-model-exempt` label with a reason)."
    )
    print(
        "  3. Re-run locally before pushing: "
        "python tools/check_threat_model_sync.py --base origin/main"
    )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Verify that boundary-crossing changes update all three HUGUR threat-model "
            "documents with matching header sync dates or include an audited exemption."
        )
    )
    parser.add_argument(
        "--base",
        default="origin/main",
        help="Base git ref for `git diff --name-only <base>...<head>` (default: origin/main).",
    )
    parser.add_argument(
        "--head",
        default="HEAD",
        help="Head git ref for diffing and reading threat-doc headers (default: HEAD).",
    )
    parser.add_argument(
        "--repo-root",
        default=None,
        help="Repository root directory (defaults to parent of tools/).",
    )
    parser.add_argument(
        "--changed-files",
        nargs="+",
        default=None,
        help="Explicit list of changed file paths to evaluate instead of running git diff.",
    )
    parser.add_argument(
        "--pr-body",
        default=None,
        help="Pull request description text (overrides GITHUB_EVENT_PATH body).",
    )
    parser.add_argument(
        "--pr-body-file",
        default=None,
        help="Path to a file containing the pull request description text.",
    )
    parser.add_argument(
        "--pr-labels",
        default=None,
        help="Comma-separated list of pull request labels (overrides GITHUB_EVENT_PATH labels).",
    )
    parser.add_argument(
        "--pr-author",
        default=None,
        help="Pull request author login (overrides GITHUB_EVENT_PATH pull_request.user.login).",
    )
    parser.add_argument(
        "--exempt-reason",
        default=None,
        help="Explicit exemption reason (fails closed if empty).",
    )
    parser.add_argument(
        "--github-event-path",
        default=None,
        help="Path to GitHub Actions event JSON payload (defaults to $GITHUB_EVENT_PATH).",
    )
    parser.add_argument(
        "--summary-file",
        default=None,
        help="Path to append Markdown summary (defaults to $GITHUB_STEP_SUMMARY).",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    repo_root = (
        Path(args.repo_root).resolve()
        if args.repo_root
        else Path(__file__).resolve().parent.parent
    )

    pr_body: Optional[str] = None
    pr_labels: List[str] = []
    pr_author: Optional[str] = None

    event_path_str = args.github_event_path or os.environ.get("GITHUB_EVENT_PATH")
    if event_path_str:
        event_path = Path(event_path_str)
        if args.github_event_path and not event_path.is_file():
            print(f"ERROR: GitHub event file not found: {event_path}", file=sys.stderr)
            return 1
        if event_path.is_file():
            try:
                pr_body, pr_labels = load_github_event_metadata(event_path)
                pr_author = load_github_event_author(event_path)
            except Exception as exc:
                print(
                    f"ERROR: Failed to parse GitHub event JSON {event_path}: {exc}",
                    file=sys.stderr,
                )
                return 1

    if args.pr_body_file:
        body_file = Path(args.pr_body_file)
        try:
            pr_body = body_file.read_text(encoding="utf-8")
        except Exception as exc:
            print(
                f"ERROR: Failed to read PR body file {body_file}: {exc}",
                file=sys.stderr,
            )
            return 1

    if args.pr_body is not None:
        pr_body = args.pr_body
    elif not pr_body and os.environ.get("PR_BODY"):
        pr_body = os.environ.get("PR_BODY")

    if args.pr_labels is not None:
        pr_labels = [lbl.strip() for lbl in args.pr_labels.split(",") if lbl.strip()]
    elif not pr_labels and os.environ.get("PR_LABELS"):
        pr_labels = [
            lbl.strip() for lbl in os.environ["PR_LABELS"].split(",") if lbl.strip()
        ]

    if args.pr_author is not None:
        pr_author = args.pr_author.strip()
    elif not pr_author and os.environ.get("PR_AUTHOR"):
        pr_author = os.environ["PR_AUTHOR"].strip()

    summary_path_str = args.summary_file or os.environ.get("GITHUB_STEP_SUMMARY")
    summary_path = Path(summary_path_str) if summary_path_str else None

    try:
        if args.changed_files is not None:
            changed_files = list(args.changed_files)
            check_git_content = False
        else:
            changed_files = get_changed_files_from_git(repo_root, args.base, args.head)
            check_git_content = True

        result = evaluate_gate(
            changed_files,
            repo_root=repo_root,
            base=args.base,
            head=args.head,
            check_git_content=check_git_content,
            pr_body=pr_body,
            pr_labels=pr_labels,
            pr_author=pr_author,
            explicit_reason=args.exempt_reason,
        )
    except Exception as exc:
        print(f"ERROR: Threat-model sync gate failed closed: {exc}", file=sys.stderr)
        return 1

    print_report(result)
    write_summary(summary_path, format_markdown_summary(result))
    return 0 if result.passed else 1


if __name__ == "__main__":
    sys.exit(main())
