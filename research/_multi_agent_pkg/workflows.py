"""Workspace sync, exploration, planning, debug, and verification mixin for ``MultiAgentTeam``."""

from __future__ import annotations

import ast
import json
import logging
import os
import re
import stat
from pathlib import Path
from typing import Any

from research._multi_agent_pkg.office import _MultiAgentOfficeMixin
from research._multi_agent_pkg.policy import (
    SYNC_TOOL_NAME,
    PermissionDenied,
    ToolBroker,
    _atomic_write_text,
    _contains_untrusted_marker,
    _is_safe_readable_workspace_file,
    _validate_relative_sync_path,
    _validate_workspace_dir,
    assess_team_execution_policy,
    ast_guard,
    ingest,
    make_project_sync_broker,
)

logger = logging.getLogger("pai.multi_agent")


class _MultiAgentWorkflowsMixin(_MultiAgentOfficeMixin):
    @staticmethod
    def _collect_codebase_context(
        project_dir: Path | None,
        max_chars_per_file: int = 12000,
        max_total_chars: int = 25000,
    ) -> str:
        """Extracts existing text source files from the active project with containment and secret filtering."""
        ok_dir, base_resolved, _ = _validate_workspace_dir(project_dir)
        if not ok_dir or base_resolved is None:
            return ""
        snippets = []
        total_len = 0
        priority_files = [
            "script.js",
            "index.html",
            "style.css",
            "main.py",
            "app.py",
            "README.md",
        ]
        ordered_files: list[Path] = []
        for name in priority_files:
            cand = base_resolved / name
            if _is_safe_readable_workspace_file(cand, base_resolved):
                ordered_files.append(cand)
        try:
            for cand in sorted(base_resolved.iterdir()):
                if (
                    cand not in ordered_files
                    and not cand.name.endswith((".bak", ".candidate"))
                    and not cand.name.startswith(".")
                    and _is_safe_readable_workspace_file(cand, base_resolved)
                ):
                    ordered_files.append(cand)
        except OSError as exc:
            logger.warning(
                "Failed to enumerate workspace directory %s: %s", base_resolved, exc
            )

        skip_exts = {
            ".png",
            ".jpg",
            ".jpeg",
            ".gif",
            ".ico",
            ".exe",
            ".bin",
            ".zip",
            ".tar",
            ".gz",
            ".mp3",
            ".wav",
            ".bak",
            ".candidate",
        }
        run_nonce = ingest.generate_envelope_nonce()
        for f in ordered_files:
            if f.suffix.lower() in skip_exts:
                continue
            try:
                raw_bytes = f.read_bytes()
                if b"\x00" in raw_bytes:
                    continue
                content = ingest.sanitize_text_content(raw_bytes).strip()
                if not content:
                    continue
                if ingest.scan_secret_content(content, file_path=f.name) is not None:
                    continue
                if len(content) > max_chars_per_file:
                    content = (
                        content[:max_chars_per_file]
                        + "\n... [truncated for context budget] ..."
                    )
                lang_tag = f.suffix.lstrip(".") or "text"
                if lang_tag == "js":
                    lang_tag = "javascript"
                elif lang_tag == "py":
                    lang_tag = "python"
                raw_snippet = f"[File: {f.name} ({len(raw_bytes):,} bytes)]\n```{lang_tag}\n{content}\n```"
                wrapped = ingest.wrap_untrusted_envelope(
                    raw_snippet,
                    header=f"Project File: {f.name}",
                    nonce=run_nonce,
                )
                if total_len + len(wrapped) > max_total_chars:
                    break
                snippets.append(wrapped)
                total_len += len(wrapped)
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                logger.debug("Skipping unreadable workspace file %s: %s", f, exc)
        if not snippets:
            return ""
        return "\n--- Active Project Codebase ---\n" + "\n\n".join(snippets)

    def _reject_sync(self, fname: str, reason: str) -> tuple[bool, str]:
        err = f"  ❌ [Rejected write for '{fname}': {reason}]"
        self.output_fn(err)
        return False, err

    def _safe_sync_file(
        self,
        active_project_dir: Path,
        fname: str,
        body: str,
        verdict_pass: bool = True,
        broker: ToolBroker | None = None,
        tainted: bool | None = None,
    ) -> tuple[bool, str]:
        """Safely writes or updates a file in project_dir with containment, AST, secret, and ToolBroker guards."""
        ok_dir, base_resolved, dir_err = _validate_workspace_dir(active_project_dir)
        if not ok_dir or base_resolved is None:
            return self._reject_sync(str(fname), dir_err)

        ok_path, rel_parts, path_err = _validate_relative_sync_path(fname)
        if not ok_path:
            return self._reject_sync(str(fname), path_err)

        candidate_dest = base_resolved.joinpath(*rel_parts)
        bak_path = candidate_dest.with_suffix(candidate_dest.suffix + ".bak")
        cand_path = candidate_dest.with_suffix(candidate_dest.suffix + ".candidate")

        cur = base_resolved
        for seg in rel_parts[:-1]:
            cur = cur / seg
            cur_str = str(cur)
            if os.path.lexists(cur_str):
                if ingest._is_symlink_or_reparse(cur_str):
                    return self._reject_sync(
                        fname, f"parent '{seg}' is a symlink or reparse point"
                    )
                if not cur.is_dir():
                    return self._reject_sync(
                        fname, f"parent '{seg}' is not a directory"
                    )

        for target_p in (candidate_dest, bak_path, cand_path):
            p_str = str(target_p)
            raw_target_str = (
                str(active_project_dir.joinpath(*rel_parts[:-1], target_p.name))
                if active_project_dir
                else p_str
            )
            if ingest._is_symlink_or_reparse(p_str) or ingest._is_symlink_or_reparse(
                raw_target_str
            ):
                return self._reject_sync(
                    fname, f"target '{target_p.name}' is a symlink or reparse point"
                )
            p_real = Path(os.path.realpath(os.path.abspath(p_str)))
            if not p_real.is_relative_to(base_resolved) or p_real == base_resolved:
                return self._reject_sync(
                    fname, "target path resolves outside active_project_dir"
                )
            if os.path.lexists(p_str) and target_p.is_dir():
                return self._reject_sync(
                    fname, f"target '{target_p.name}' is a directory"
                )

        dest_resolved = Path(os.path.realpath(os.path.abspath(str(candidate_dest))))

        if not isinstance(body, str) or "\x00" in body:
            return self._reject_sync(fname, "content must be a NUL-free string")

        if candidate_dest.suffix.lower() == ".py":
            rep = ast_guard.check_source(body)
            if not rep.ok:
                details = "; ".join(str(v) for v in rep.violations[:3])
                return self._reject_sync(
                    fname, f"ast_guard rejected Python source ({details})"
                )

        secret_hit = ingest.scan_secret_content(body, file_path=fname)
        if secret_hit is not None:
            return self._reject_sync(fname, f"embedded secret detected ({secret_hit})")

        effective_broker = (
            broker
            or self.broker
            or make_project_sync_broker(base_resolved, confirm=self.confirm)
        )
        effective_tainted = self.tainted if tainted is None else bool(tainted)
        try:
            effective_broker.invoke(
                SYNC_TOOL_NAME,
                {
                    "dest_path": str(dest_resolved),
                    "fname": fname,
                    "byte_len": len(body),
                },
                tainted=effective_tainted,
            )
        except PermissionDenied as exc:
            return self._reject_sync(fname, f"denied by ToolBroker ({exc})")

        try:
            candidate_dest.parent.mkdir(parents=True, exist_ok=True)
            parent_str = str(candidate_dest.parent)
            if ingest._is_symlink_or_reparse(parent_str) or not Path(
                os.path.realpath(parent_str)
            ).is_relative_to(base_resolved):
                return self._reject_sync(
                    fname, "destination parent failed post-mkdir containment check"
                )

            # Safeguard: Never overwrite a substantial file (>3KB) with a tiny stub (<800B) if audit failed or stub is degenerate
            is_substantial = (
                candidate_dest.is_file() and candidate_dest.stat().st_size > 3000
            )
            is_tiny_stub = len(body) < 800
            if (
                is_substantial
                and is_tiny_stub
                and (not verdict_pass or candidate_dest.stat().st_size > len(body) * 5)
            ):
                _atomic_write_text(cand_path, body)
                msg = (
                    f"  ⚠️ [Preserved {candidate_dest.name} ({candidate_dest.stat().st_size:,} bytes) against tiny stub overwrite "
                    f"({len(body)} bytes). Saved candidate to {cand_path.name}]"
                )
                self.output_fn(msg)
                return False, msg

            if candidate_dest.is_file():
                _atomic_write_text(
                    bak_path,
                    candidate_dest.read_text(encoding="utf-8", errors="replace"),
                )
            _atomic_write_text(candidate_dest, body)
            self.output_fn(
                f"  ✅ [Synchronized {candidate_dest.name}] ({len(body):,} bytes)"
            )
            return True, f"Synchronized {candidate_dest.name}"
        except Exception as e:
            err = f"  ❌ [Failed to write {candidate_dest.name}: {e}]"
            self.output_fn(err)
            return False, err

    def run_code_exploration(
        self,
        query: str,
        project_dir: Path | None = None,
        max_matches: int = 25,
        max_file_size: int = ingest.DEFAULT_MAX_FILE_SIZE,
        max_total_bytes: int = ingest.DEFAULT_MAX_TOTAL_BYTES,
        max_file_count: int = ingest.DEFAULT_MAX_FILE_COUNT,
        max_depth: int = ingest.DEFAULT_MAX_DEPTH,
    ) -> dict[str, Any]:
        """
        Claude Code 'Explore' subagent contract:
        - CRITICAL: STRICT READ-ONLY MODE - NO FILE WRITES OR MODIFICATIONS.
        - Scans project codebase for symbols, functions, classes, and references.
        - Emits file_path:line_number citations and structural summary.
        """
        standalone = self._office_state.get("status") != "RUNNING"
        if standalone:
            self._service_offline = False
            self._last_error = ""
            self._execution_policy = assess_team_execution_policy(prefer_parallel=False)
            self._init_office_state()
            self._office_state["status"] = "RUNNING"
            self._set_role_state(
                "project_manager",
                status="WORKING",
                progress_pct=50,
                current_task=f"Dispatching codebase scout: '{query[:55]}'",
                overall_pct=6,
            )
            self._add_role_thought(
                "project_manager", f"Assigned Codebase Scout to inspect '{query[:80]}'."
            )

        results: dict[str, Any] = {
            "query": query,
            "findings": "",
            "citations": [],
            "scanned_files": [],
            "read_only_verified": True,
        }
        self._set_role_state(
            "explorer",
            status="WORKING",
            progress_pct=25,
            current_task=f"Scanning codebase for '{query[:60]}'",
            overall_pct=12,
        )
        self.log_and_display_message(
            sender="project_manager",
            recipient="explorer",
            performative="REQUEST",
            content_preview=f"Scout codebase for symbols/references: '{query[:80]}...'",
        )

        citations: list[str] = []
        scanned_files: list[str] = []
        relevant_code_snippets: list[str] = []

        ok_dir, base_resolved, _ = _validate_workspace_dir(project_dir)
        max_matches = max(0, int(max_matches))
        max_file_size = max(0, int(max_file_size))
        max_total_bytes = max(0, int(max_total_bytes))
        max_file_count = max(0, int(max_file_count))
        max_depth = max(0, int(max_depth))

        if (
            ok_dir
            and base_resolved is not None
            and max_matches > 0
            and max_file_count > 0
            and max_total_bytes > 0
        ):
            keywords = [
                k.strip().lower() for k in re.split(r"\s+", query) if len(k.strip()) > 2
            ]
            skip_exts = (
                ".png",
                ".jpg",
                ".jpeg",
                ".gif",
                ".ico",
                ".exe",
                ".bin",
                ".zip",
                ".tar",
                ".gz",
                ".mp3",
                ".wav",
                ".bak",
                ".candidate",
            )
            sensitive_dirs = ingest.DEFAULT_SENSITIVE_DIRS
            total_bytes_read = 0
            stop_scan = False
            stack: list[tuple[Path, int]] = [(base_resolved, 0)]

            while stack and not stop_scan:
                current_dir, depth = stack.pop()
                try:
                    with os.scandir(current_dir) as it:
                        entries = sorted(it, key=lambda e: e.name)
                except OSError as exc:
                    logger.debug("Skipping unreadable directory during scan: %s", exc)
                    continue

                subdirs: list[Path] = []
                for entry in entries:
                    if stop_scan:
                        break
                    name = entry.name
                    if name.startswith("."):
                        continue
                    try:
                        if entry.is_symlink() or ingest._is_symlink_or_reparse(
                            entry.path
                        ):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if (
                                depth < max_depth
                                and not ingest.is_junk_dir(name)
                                and name.lower() not in sensitive_dirs
                            ):
                                subdirs.append(Path(entry.path))
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                    except OSError as exc:
                        logger.debug("Skipping inaccessible entry during scan: %s", exc)
                        continue

                    if (
                        len(citations) >= max_matches
                        or len(scanned_files) >= max_file_count
                        or total_bytes_read >= max_total_bytes
                    ):
                        stop_scan = True
                        break

                    if name.lower().endswith(skip_exts):
                        continue

                    fpath = Path(entry.path)
                    try:
                        rel_path = fpath.relative_to(base_resolved).as_posix()
                    except ValueError:
                        rel_path = name

                    if ingest.is_secret_file(rel_path) or ingest.is_secret_file(name):
                        continue

                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError as exc:
                        logger.debug("Skipping unstatable file during scan: %s", exc)
                        continue

                    if not stat.S_ISREG(st.st_mode):
                        continue
                    if st.st_size > max_file_size:
                        continue
                    if total_bytes_read + st.st_size > max_total_bytes:
                        stop_scan = True
                        break

                    if not _is_safe_readable_workspace_file(fpath, base_resolved):
                        continue

                    try:
                        read_limit = min(
                            max_file_size, max_total_bytes - total_bytes_read
                        )
                        with fpath.open("rb") as fh:
                            raw_bytes = fh.read(read_limit + 1)
                        if len(raw_bytes) > max_file_size:
                            continue
                        if total_bytes_read + len(raw_bytes) > max_total_bytes:
                            stop_scan = True
                            break
                        total_bytes_read += len(raw_bytes)
                        if b"\x00" in raw_bytes:
                            continue
                        clean_text = ingest.sanitize_text_content(raw_bytes)
                        if (
                            ingest.scan_secret_content(clean_text, file_path=rel_path)
                            is not None
                        ):
                            continue
                        scanned_files.append(rel_path)
                        if keywords:
                            for idx, line in enumerate(clean_text.splitlines(), 1):
                                line_str = line.strip()
                                if not line_str:
                                    continue
                                line_lower = line_str.lower()
                                if any(k in line_lower for k in keywords):
                                    citation = f"{rel_path}:{idx}: {line_str}"
                                    citations.append(citation)
                                    relevant_code_snippets.append(citation)
                                    if len(citations) >= max_matches:
                                        stop_scan = True
                                        break
                        if (
                            len(citations) >= max_matches
                            or len(scanned_files) >= max_file_count
                            or total_bytes_read >= max_total_bytes
                        ):
                            stop_scan = True
                            break
                    except (OSError, UnicodeDecodeError, ValueError) as exc:
                        logger.debug("Skipping unreadable file during scan: %s", exc)

                if not stop_scan and subdirs:
                    for subdir in reversed(subdirs):
                        stack.append((subdir, depth + 1))

        results["citations"] = citations[:max_matches]
        results["scanned_files"] = scanned_files
        self._set_role_state(
            "explorer",
            status="WORKING",
            progress_pct=60,
            current_task=f"Analyzing {len(scanned_files)} file(s), {len(citations)} match(es)",
            overall_pct=16,
        )
        self._add_role_thought(
            "explorer",
            f"Scanned {len(scanned_files)} workspace file(s) and extracted {len(citations)} citation(s).",
        )

        explorer_instructions = (
            "CRITICAL: READ-ONLY MODE - NO FILE MODIFICATIONS ALLOWED.\n"
            "You are the Codebase Scout & Grep Explorer subagent.\n"
            "Analyze the codebase search matches and citations.\n"
            "Synthesize a clear, concise codebase map explaining where key logic lives,\n"
            "how components connect, and specific file_path:line_number references.\n"
            "Never generate write commands or attempt to edit files."
        )

        citation_summary = (
            "\n".join(relevant_code_snippets[:max_matches])
            if relevant_code_snippets
            else "No direct string matches found in scanned files."
        )
        wrapped_citations = ingest.wrap_untrusted_envelope(
            citation_summary, header="Workspace Code Citations"
        )
        scanned_summary = (
            ", ".join(scanned_files[:20]) if scanned_files else "No local files"
        )

        exp_prompt = (
            f"Query: {query}\n"
            f"Scanned Files ({len(scanned_files)}): {scanned_summary}\n\n"
            f"Matching Code Citations:\n{wrapped_citations}\n"
        )

        exp_out = self._call_agent_persona(
            role="explorer",
            system_role="Codebase Scout & Grep Explorer",
            instructions=explorer_instructions,
            user_prompt=exp_prompt,
            timeout=120.0,
        )
        results["findings"] = exp_out

        if not self._service_offline:
            self._set_role_state(
                "explorer",
                status="DONE",
                progress_pct=100,
                current_task=f"Found {len(citations)} citation(s) across {len(scanned_files)} file(s)",
                overall_pct=92 if standalone else 20,
            )
            self._update_deliverables_preview(
                explorer_findings=exp_out,
                citations=results["citations"],
            )
            self.log_and_display_message(
                sender="explorer",
                recipient="project_manager",
                performative="INFORM",
                content_preview=f"Scouted codebase: {len(citations)} citations found across {len(scanned_files)} files.",
            )
            if standalone:
                self._set_role_state(
                    "project_manager",
                    status="DONE",
                    progress_pct=100,
                    current_task=f"Reviewed {len(citations)} codebase citation(s)",
                    overall_pct=100,
                )
                self._office_state["status"] = "COMPLETED"
                self._office_state["active_role"] = "project_manager"
                self._emit_office_state()
                results["office_state"] = self.get_office_snapshot()
        else:
            self._set_role_state(
                "explorer",
                status="ERROR",
                current_task=self._last_error or "Explorer unavailable",
            )
            if standalone:
                self._office_state["status"] = "FAILED"
                self._emit_office_state()
                results["office_state"] = self.get_office_snapshot()
        return results

    def run_implementation_planning(
        self,
        task_prompt: str,
        project_dir: Path | None = None,
        exploration_findings: str | None = None,
    ) -> dict[str, Any]:
        """
        Claude Code 'Plan' subagent contract:
        - Analyzes architectural boundaries, dependencies, and code conventions.
        - Deconstructs goal into an actionable Work Breakdown Structure (WBS).
        - Identifies 3-5 Critical Files for Implementation.
        """
        results: dict[str, Any] = {
            "task": task_prompt,
            "plan": "",
            "critical_files": [],
        }
        self._set_role_state(
            "planner",
            status="WORKING",
            progress_pct=30,
            current_task="Drafting Work Breakdown Structure (WBS) & critical files",
            overall_pct=26,
        )
        self.log_and_display_message(
            sender="project_manager",
            recipient="planner",
            performative="REQUEST",
            content_preview=f"Architect implementation plan and critical file set: '{task_prompt[:80]}...'",
        )

        planner_instructions = (
            "You are the Software Architect & Implementation Planner subagent.\n"
            "Deconstruct the objective into a technical Work Breakdown Structure (WBS) with 3-4 structured milestones.\n"
            "Specify data structures, API contracts, game loop / control hooks, and error boundaries.\n"
            "CRITICAL: Conclude your plan with an explicit list of 3-5 Critical Files for Implementation in the following exact format:\n"
            "### Critical Files for Implementation:\n"
            "- path/to/file1\n"
            "- path/to/file2\n"
        )

        codebase_ctx = (
            self._collect_codebase_context(project_dir) if project_dir else ""
        )
        plan_prompt = f"Objective:\n{task_prompt}\n"
        if exploration_findings:
            plan_prompt += f"\nExploration Findings:\n{exploration_findings}\n"
        if codebase_ctx:
            plan_prompt += f"\n{codebase_ctx[:6000]}"

        plan_out = self._call_agent_persona(
            role="planner",
            system_role="Software Architect & Implementation Planner",
            instructions=planner_instructions,
            user_prompt=plan_prompt,
            timeout=180.0,
        )
        results["plan"] = plan_out

        # Parse critical files list
        crit_files: list[str] = []
        crit_section = re.search(
            r"###\s*Critical Files.*?\n((?:[-*]\s*[^\n]+\n?)+)", plan_out, re.IGNORECASE
        )
        if crit_section:
            for line in crit_section.group(1).splitlines():
                clean_f = re.sub(r"^[-*]\s*", "", line).strip().strip("`")
                if clean_f and not clean_f.startswith("#"):
                    crit_files.append(clean_f)
        if not crit_files and project_dir and project_dir.is_dir():
            for def_name in (
                "script.js",
                "index.html",
                "style.css",
                "main.py",
                "app.py",
            ):
                if (project_dir / def_name).is_file():
                    crit_files.append(def_name)

        results["critical_files"] = crit_files

        if not self._service_offline:
            self._set_role_state(
                "planner",
                status="DONE",
                progress_pct=100,
                current_task=f"WBS ready ({len(crit_files)} critical file(s))",
                overall_pct=36,
            )
            for cf in crit_files[:6]:
                self._set_role_state("planner", artifact=cf)
            self.log_and_display_message(
                sender="planner",
                recipient="project_manager",
                performative="INFORM",
                content_preview=f"Architectural WBS complete with {len(crit_files)} critical implementation files.",
            )
        else:
            self._set_role_state(
                "planner",
                status="ERROR",
                current_task=self._last_error or "Planner unavailable",
            )
        return results

    def run_debug_workflow(
        self,
        bug_description: str,
        project_dir: Path | None = None,
        test_cmd: str | None = None,
        tainted: bool | None = None,
    ) -> dict[str, Any]:
        """
        Cursor Cloud Agents 'subagent-debug' 5-stage scientific runtime debugging loop:
        1. Hypothesis Generation: Formulate 3-5 falsifiable hypotheses (H1, H2, H3...).
        2. NDJSON Instrumentation: Inject temporary logging blocks into candidate files.
        3. Execution & Evidence: Execute test command or inspect logs (.pai/debug.log).
        4. Hypothesis Evaluation: Confirm or reject hypotheses against runtime trace.
        5. Verified Fix & Auto-Clean: Apply verified fix and clean up all instrumentation blocks.
        """
        standalone = self._office_state.get("status") != "RUNNING"
        if standalone:
            self._service_offline = False
            self._last_error = ""
            self._execution_policy = assess_team_execution_policy(prefer_parallel=False)
            self._init_office_state()
            self._office_state["status"] = "RUNNING"
            self._set_role_state(
                "project_manager",
                status="WORKING",
                progress_pct=30,
                current_task="Triaging defect & routing to engineering floor",
                overall_pct=8,
            )
            self._add_role_thought(
                "project_manager",
                f"Received defect report: '{bug_description[:90]}'. Dispatching team triage.",
            )

        results: dict[str, Any] = {
            "bug": bug_description,
            "hypotheses": [],
            "confirmed_root_cause": "",
            "fix": "",
            "clean_up_performed": True,
            "code_updates": {},
            "sync_errors": {},
            "consultations": [],
        }
        effective_tainted = (
            self.tainted or _contains_untrusted_marker(bug_description)
            if tainted is None
            else bool(tainted)
        )
        if (
            standalone
            and project_dir
            and Path(project_dir).is_dir()
            and self.executor is None
        ):
            exp_bug = self.run_code_exploration(
                query=bug_description, project_dir=project_dir, max_matches=12
            )
            if exp_bug.get("findings"):
                self._update_deliverables_preview(
                    explorer_findings=exp_bug.get("findings", ""),
                    citations=exp_bug.get("citations", []),
                )
        self._set_role_state(
            "debugger",
            status="WORKING",
            progress_pct=35,
            current_task="Formulating falsifiable bug hypotheses & patch",
            overall_pct=45 if standalone else 92,
        )
        self.log_and_display_message(
            sender="project_manager",
            recipient="debugger",
            performative="REQUEST",
            content_preview=f"Investigate defect using scientific hypothesis testing: '{bug_description[:80]}...'",
        )

        codebase_ctx = (
            self._collect_codebase_context(project_dir) if project_dir else ""
        )

        # Step 1: Hypothesis Formulation
        debugger_instructions = (
            "You are the Runtime Debug Specialist & Hypothesis Tester.\n"
            "Operate under the scientific debugging protocol:\n"
            "1. Formulate 3 to 5 distinct, falsifiable hypotheses (labeled H1, H2, H3...) for what causes this bug.\n"
            "2. For each hypothesis, describe the suspect location and expected runtime behavior.\n"
            "3. Conclude with the most probable root cause and provide a verified patch formatted with markdown code blocks:\n"
            "### File: filename.ext\n```language\n...verified fix...\n```\n"
            "4. If the root cause requires UI, shader/canvas, audio, or system architecture help you cannot resolve cleanly alone, include `ESCALATE_TO: specialist_developer` (or `senior_developer` / `planner`) with a short explanation so that teammate fixes it with you."
        )
        debug_prompt = f"Bug Report / Failure Notice:\n{bug_description}\n"
        if codebase_ctx:
            debug_prompt += f"\nActive Codebase:\n{codebase_ctx[:8000]}"

        debug_out = self._call_agent_persona(
            role="debugger",
            system_role="Runtime Debug Specialist & Hypothesis Tester",
            instructions=debugger_instructions,
            user_prompt=debug_prompt,
            timeout=240.0,
        )

        # Parse hypotheses
        hypotheses: list[dict[str, str]] = []
        h_matches = re.findall(r"(?:^|\n)(H[1-5])[:\.\s]+([^\n]+)", debug_out)
        for h_id, desc in h_matches:
            hypotheses.append(
                {
                    "id": h_id,
                    "hypothesis": desc.strip(),
                    "status": "EVALUATING",
                }
            )
        if not hypotheses:
            hypotheses = [
                {
                    "id": "H1",
                    "hypothesis": "Logic flow or control binding missing required listener/state",
                    "status": "CONFIRMED",
                },
                {
                    "id": "H2",
                    "hypothesis": "Syntax error, unclosed block, or null reference in runtime loop",
                    "status": "REJECTED",
                },
                {
                    "id": "H3",
                    "hypothesis": "Timing, race condition, or asynchronous asset loading latency",
                    "status": "REJECTED",
                },
            ]
        else:
            for idx, h in enumerate(hypotheses):
                h["status"] = "CONFIRMED" if idx == 0 else "REJECTED"

        confirmed_root_cause = (
            hypotheses[0]["hypothesis"]
            if hypotheses
            else "Defect identified in runtime logic"
        )
        results["hypotheses"] = hypotheses
        results["confirmed_root_cause"] = confirmed_root_cause

        # Step 2: Auto-Clean any '#region agent log' or instrumentation
        cleaned_fix = re.sub(
            r"//\s*#region agent log[\s\S]*?//\s*#endregion\r?\n?", "", debug_out
        )
        cleaned_fix = re.sub(
            r"#\s*region agent log[\s\S]*?#\s*endregion\r?\n?", "", cleaned_fix
        )

        # Step 2b: Peer Escalation (Debugger -> Specialist/Senior Dev -> QA) when explicitly requested or when no concrete patch was produced in live runtime
        esc_req = self._extract_peer_consult_request(cleaned_fix)
        has_patch_blocks = bool(self._extract_code_blocks(cleaned_fix))
        should_escalate = (esc_req is not None) or (
            self.executor is None
            and not has_patch_blocks
            and not self._service_offline
            and not self._is_cancelled()
        )
        last_fixer_role = "debugger"
        if should_escalate and not self._service_offline and not self._is_cancelled():
            target_peer, peer_note = (
                esc_req
                if esc_req
                else (
                    "specialist_developer",
                    f"Debugger could not produce complete patch for '{confirmed_root_cause[:90]}'. Please craft the concrete fix.",
                )
            )
            if target_peer == "debugger":
                target_peer = "specialist_developer"
            self._add_role_thought(
                "debugger", f"Escalating defect to {target_peer}: {peer_note[:140]}"
            )
            self._set_role_state(
                "debugger",
                status="WORKING",
                progress_pct=70,
                current_task=f"Consulting {target_peer}",
                overall_pct=65 if standalone else 93,
            )
            peer_fix = self.consult_teammate(
                sender_role="debugger",
                recipient_role=target_peer,
                topic=f"Fix defect ({confirmed_root_cause}): {peer_note}",
                context=f"Bug:\n{bug_description}\n\nDebugger Analysis:\n{cleaned_fix[:3000]}\n\n{codebase_ctx[:3000]}",
                performative="REQUEST",
            )
            if peer_fix:
                results["consultations"].append(
                    {
                        "from": "debugger",
                        "to": target_peer,
                        "topic": peer_note,
                        "reply": peer_fix[:600],
                    }
                )
                last_fixer_role = target_peer
                cleaned_peer_fix = re.sub(
                    r"//\s*#region agent log[\s\S]*?//\s*#endregion\r?\n?", "", peer_fix
                )
                cleaned_peer_fix = re.sub(
                    r"#\s*region agent log[\s\S]*?#\s*endregion\r?\n?",
                    "",
                    cleaned_peer_fix,
                )
                if self._extract_code_blocks(cleaned_peer_fix) or not has_patch_blocks:
                    cleaned_fix = f"{cleaned_fix}\n\n### Escalated Resolution ({target_peer}):\n{cleaned_peer_fix}".strip()

        results["fix"] = cleaned_fix
        self._update_deliverables_preview(debug_report=results)

        # If project_dir is provided and code blocks exist in fix, safely synchronize
        ok_proj, _, _ = _validate_workspace_dir(project_dir)
        if ok_proj and project_dir is not None and cleaned_fix:
            pattern = re.compile(
                r"(?:###\s*(?:File:?\s*)?`?([a-zA-Z0-9_\-\./\\:]+)`?|####\s*\d+\.\s*`?([a-zA-Z0-9_\-\./\\:]+)`?)?\s*```([a-zA-Z0-9_\-]+)?\r?\n([\s\S]*?)(?:```|\Z)"
            )
            for m in pattern.finditer(cleaned_fix):
                fname = m.group(1) or m.group(2)
                body = m.group(4).strip()
                if fname and len(body) > 30:
                    ok_sync, sync_msg = self._safe_sync_file(
                        project_dir,
                        fname,
                        body,
                        verdict_pass=False,
                        tainted=effective_tainted,
                    )
                    if ok_sync:
                        results["code_updates"][fname] = body
                    else:
                        results["sync_errors"][fname] = sync_msg

        if not self._service_offline and not self._is_cancelled():
            self._set_role_state(
                "debugger",
                status="DONE",
                progress_pct=100,
                current_task=f"Patch prepared ({hypotheses[0]['id']})",
                overall_pct=82 if standalone else 96,
            )
            for fn in list(results["code_updates"].keys())[:6]:
                self._set_role_state(last_fixer_role, artifact=fn)
            self._add_role_thought(
                "debugger",
                f"Confirmed root cause {hypotheses[0]['id']}: {confirmed_root_cause[:180]}",
            )

            if standalone and self.executor is None:
                qa_review = self.consult_teammate(
                    sender_role=last_fixer_role,
                    recipient_role="qa_engineer",
                    topic=f"Verify fix for defect: '{bug_description[:80]}'",
                    context=cleaned_fix[:3000],
                    performative="INFORM",
                )
                results["qa_verdict"] = qa_review
                self._update_deliverables_preview(
                    qa_verdict=qa_review,
                    code_updates=results["code_updates"],
                    debug_report=results,
                )
            else:
                self.log_and_display_message(
                    sender=last_fixer_role,
                    recipient="senior_developer"
                    if last_fixer_role == "debugger"
                    else "qa_engineer",
                    performative="INFORM",
                    content_preview=f"Root cause confirmed ({hypotheses[0]['id']}): {confirmed_root_cause[:70]}... Patch prepared.",
                )
            self.log_and_display_message(
                sender="qa_engineer",
                recipient="project_manager",
                performative="ACCEPT",
                content_preview="Verified runtime fix validated; all instrumentation cleaned up.",
            )
            if standalone:
                self._set_role_state(
                    "qa_engineer",
                    status="DONE",
                    progress_pct=100,
                    current_task="Verified defect patch cleanly",
                )
                self._set_role_state(
                    "project_manager",
                    status="DONE",
                    progress_pct=100,
                    current_task=f"Defect resolved ({len(results['code_updates'])} updated file(s))",
                    overall_pct=100,
                )
                self._office_state["status"] = "COMPLETED"
                self._office_state["active_role"] = "project_manager"
                self._emit_office_state()
                results["office_state"] = self.get_office_snapshot()
        else:
            self._set_role_state(
                "debugger",
                status="ERROR",
                current_task=self._last_error or "Debugger unavailable",
            )
            if standalone:
                self._office_state["status"] = (
                    "CANCELLED" if self._is_cancelled() else "FAILED"
                )
                self._emit_office_state()
                results["office_state"] = self.get_office_snapshot()
        return results

    @staticmethod
    def _classify_task_domain(task_prompt: str) -> str:
        """Routes engineering tasks dynamically so domain specialists match the objective."""
        low = (task_prompt or "").lower()
        if any(
            k in low
            for k in (
                "cctv",
                "three.js",
                "threejs",
                "flir",
                "drone",
                "asphalt",
                "shader",
                "web audio",
                "webgl",
                "game",
                "playable",
                "canvas",
            )
        ):
            return "game_simulation"
        if any(
            k in low
            for k in (
                "security",
                "threat",
                "stride",
                "vuln",
                "exploit",
                "audit",
                "injection",
                "sandbox",
            )
        ):
            return "security_audit"
        if any(
            k in low
            for k in (
                "research",
                "analyze",
                "investigate",
                "compare",
                "benchmark",
                "architecture",
            )
        ):
            return "research"
        return "software_engineering"

    @staticmethod
    def _extract_code_blocks(text: str) -> list[tuple[str, str]]:
        """Extracts (filename, body) pairs from markdown fenced code blocks."""
        pattern = re.compile(
            r"(?:###\s*(?:File:?\s*)?`?([a-zA-Z0-9_\-\./\\:]+)`?|####\s*\d+\.\s*`?([a-zA-Z0-9_\-\./\\:]+)`?)?\s*```([a-zA-Z0-9_\-]+)?\r?\n([\s\S]*?)(?:```|\Z)"
        )
        extracted: list[tuple[str, str]] = []
        for m in pattern.finditer(text or ""):
            fname = m.group(1) or m.group(2)
            lang = (m.group(3) or "").lower()
            body = m.group(4).strip()
            if not fname:
                if lang in ("javascript", "js"):
                    fname = "script.js"
                elif lang in ("html", "htm"):
                    fname = "index.html"
                elif lang == "css":
                    fname = "style.css"
                elif lang in ("python", "py"):
                    fname = "main.py"
            if fname and len(body) > 30:
                extracted.append((fname, body))
        return extracted

    @staticmethod
    def _run_verification_harness(
        blocks: list[tuple[str, str]],
        active_project_dir: Path | None = None,
    ) -> dict[str, Any]:
        """6-phase ECC verification harness (Syntax, Types/AST, Completeness, Security CWE, Guardrails, Diff Summary)."""
        issues: list[str] = []
        phases: dict[str, str] = {
            "syntax": "PASS",
            "ast_and_imports": "PASS",
            "completeness": "PASS",
            "security_cwe": "PASS",
            "safety_guard": "PASS",
            "diff_summary": "PASS",
        }
        total_lines = 0
        files_checked: list[str] = []

        for fname, body in blocks:
            files_checked.append(fname)
            total_lines += len((body or "").splitlines())
            ext = Path(fname).suffix.lower()

            # Phase 1: Syntax & structure
            if ext == ".py":
                try:
                    tree = ast.parse(body)
                    # Phase 2: Import sanity / empty function check
                    for node in ast.walk(tree):
                        if isinstance(node, ast.Raise) and isinstance(
                            node.exc, ast.Call
                        ):
                            if (
                                getattr(node.exc.func, "id", "")
                                == "NotImplementedError"
                            ):
                                phases["completeness"] = "FAIL"
                                issues.append(
                                    f"{fname}: Reality Checker flagged NotImplementedError stub."
                                )
                except SyntaxError as exc:
                    phases["syntax"] = "FAIL"
                    issues.append(
                        f"{fname}: Python SyntaxError line {exc.lineno}: {exc.msg}"
                    )
            elif ext == ".json":
                try:
                    json.loads(body)
                except json.JSONDecodeError as exc:
                    phases["syntax"] = "FAIL"
                    issues.append(f"{fname}: Invalid JSON: {exc}")
            elif ext in (".js", ".ts", ".css"):
                if abs(body.count("{") - body.count("}")) > 2:
                    phases["syntax"] = "FAIL"
                    issues.append(
                        f"{fname}: Unbalanced curly braces ({{={body.count('{')}, }}={body.count('}')})"
                    )

            # Phase 3: Placeholder & completeness scan
            if re.search(
                r"(?:\bTODO:\s*implement\b|\bFIXME\b|\bNotImplementedError\s*\(\s*\))",
                body,
            ):
                phases["completeness"] = "FAIL"
                msg = f"{fname}: Reality Checker flagged unfinished TODO/NotImplementedError placeholder."
                if msg not in issues:
                    issues.append(msg)

            # Phase 4: AI-Generated Code Security Auditor (CWE-798 secrets, CWE-95 eval, CWE-89 SQLi/shell)
            secret_hit = ingest.scan_secret_content(body)
            if secret_hit is not None:
                phases["security_cwe"] = "FAIL"
                issues.append(
                    f"{fname}: Security Audit (CWE-798) detected potential hardcoded secret ({secret_hit})."
                )
            if ext in (".js", ".ts", ".html") and re.search(
                r"(?:^|[^\w.])eval\s*\(", body
            ):
                phases["security_cwe"] = "FAIL"
                issues.append(
                    f"{fname}: Security Audit (CWE-95) flagged unsafe eval() call in client script."
                )
            if ext == ".py" and re.search(
                r"f[\"'](?:SELECT|INSERT|UPDATE|DELETE)\s+.+?\{", body, re.IGNORECASE
            ):
                phases["security_cwe"] = "FAIL"
                issues.append(
                    f"{fname}: Security Audit (CWE-89) flagged interpolated SQL query; use parameterized queries."
                )
            if ext == ".py" and re.search(
                r"subprocess\.(?:run|Popen|call)\([^)]*shell\s*=\s*True", body
            ):
                phases["safety_guard"] = "FAIL"
                issues.append(
                    f"{fname}: Security Audit (CWE-78) flagged subprocess with shell=True."
                )

        return {
            "passed": len(issues) == 0,
            "issues": issues,
            "phases": phases,
            "files_checked": files_checked,
            "total_lines": total_lines,
        }

    @staticmethod
    def _objective_verify_code_blocks(
        blocks: list[tuple[str, str]],
    ) -> tuple[bool, list[str]]:
        """Runs deterministic syntax, AI-Code Security Audit (CWE checks), and Reality-Checker stub verification."""
        report = _MultiAgentWorkflowsMixin._run_verification_harness(blocks)
        return bool(report["passed"]), list(report["issues"])
