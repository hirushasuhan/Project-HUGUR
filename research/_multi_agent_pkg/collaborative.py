"""Collaborative sprint and summoned panel workflow mixin for ``MultiAgentTeam``."""

from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

from research._multi_agent_pkg.policy import (
    BudgetPolicy,
    CRASHTracker,
    RadialExplorer,
    SkillDistiller,
    SubconsciousBlackboard,
    ThoughtGraph,
    TicketBoard,
    _contains_untrusted_marker,
    _get_default_skill_distiller,
    _is_safe_readable_workspace_file,
    _validate_workspace_dir,
    assess_team_execution_policy,
    build_agent_persona_context,
    classify_nexus_runbook,
    extract_structured_verdict,
    format_nexus_handoff,
    format_role_cognitive_prompt,
    ingest,
    resolve_agent_mentions,
)

logger = logging.getLogger("pai.multi_agent")


class _MultiAgentCollaborativeMixin:
    def run_collaborative_workflow(
        self,
        task_prompt: str,
        active_project_dir: Path | None = None,
        include_graphql: bool = False,
        graphql_endpoint: str | None = None,
        enable_auto_debug: bool = True,
        deep_think: bool = True,
        max_quality_rounds: int = 3,
        topology: str = "sequential_pipeline",
        runbook: str = "auto",
        learned_skills_context: str = "",
        summoned_agents: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """

        Executes an end-to-end multi-agent SDLC & NEXUS Deep Reasoning workflow:

        0. Explorer: Read-only codebase reconnaissance & symbol citations

        1. PM & Planner: NEXUS Runbook selection + WBS plan

        2. Optional GraphQL Schema Discovery

        3. Domain-Adaptive Specialist Dev (Frontend/UX, Backend/Software Architect, Security Auditor, Graphics/Audio, or @summoned Agency Roles)

        4. Senior Dev: Complete implementation grounded in NEXUS handoff, ThoughtGraph & Learned Skills

        5. QA Engineer & Reality Checker + Objective Security/Syntax Gate

        6. Multi-Round Self-Healing Debug & Refinement Loop (up to max_quality_rounds)

        7. Zero-Incomplete-Leaves Gate, PM Atomic Disk Sync & Skill Distillation.

        """

        active_summoned: list[dict[str, Any]] = []

        seen_sum_ids = set()

        for ag in summoned_agents or []:
            aid = str(ag.get("id") or "")

            if aid and aid not in seen_sum_ids:
                seen_sum_ids.add(aid)

                active_summoned.append(ag)

        if resolve_agent_mentions is not None:
            m_res = resolve_agent_mentions(task_prompt)

            for ag in m_res.matched_agents:
                aid = str(ag.get("id") or "")

                if aid and aid not in seen_sum_ids:
                    seen_sum_ids.add(aid)

                    active_summoned.append(ag)

        summoned_by_role: dict[str, list[dict[str, Any]]] = {}

        for ag in active_summoned:
            summoned_by_role.setdefault(
                str(ag.get("nexus_role") or "specialist_developer"), []
            ).append(ag)

        summoned_ctx_xml = (
            build_agent_persona_context(active_summoned, max_chars=2600)
            if active_summoned and build_agent_persona_context is not None
            else ""
        )

        domain = self._classify_task_domain(task_prompt)

        selected_runbook = (
            classify_nexus_runbook(task_prompt, requested_runbook=runbook)
            if classify_nexus_runbook is not None
            else {
                "slug": "startup_mvp",
                "mode": "NEXUS-Sprint",
                "title": "Startup MVP",
                "checklist": [],
            }
        )

        effective_skills_ctx = learned_skills_context

        if not effective_skills_ctx and SkillDistiller is not None:
            try:
                distiller = _get_default_skill_distiller()

                if distiller is not None:
                    effective_skills_ctx, _ = distiller.build_skills_context(
                        query=task_prompt, max_chars=1400
                    )

            except Exception:
                effective_skills_ctx = ""

        if summoned_ctx_xml:
            effective_skills_ctx = (
                f"{summoned_ctx_xml}\n\n{effective_skills_ctx}".strip()
            )

        results: dict[str, Any] = {
            "task": task_prompt,
            "domain": domain,
            "topology": topology,
            "nexus_runbook": {
                "slug": selected_runbook.get("slug"),
                "mode": selected_runbook.get("mode"),
                "title": selected_runbook.get("title"),
            },
            "summoned_agents": [
                {
                    "id": a.get("id"),
                    "short_alias": a.get("short_alias") or a.get("id"),
                    "name": a.get("name"),
                    "division": a.get("division"),
                    "nexus_role": a.get("nexus_role"),
                }
                for a in active_summoned
            ],
            "deep_think": bool(deep_think),
            "plan": "",
            "graphql_context": "",
            "specialist_assets": "",
            "code_updates": {},
            "sync_errors": {},
            "qa_verdict": "",
            "explorer_findings": "",
            "citations": [],
            "critical_files": [],
            "debug_report": {},
            "quality_rounds": 0,
            "objective_checks": {"passed": True, "issues": []},
            "thought_graph_id": "",
            "crash_summary": {},
            "blackboard_insights": [],
            "zero_incomplete_leaves": True,
            "learned_skill": None,
        }

        self._service_offline = False

        self._last_error = ""

        self._execution_policy = assess_team_execution_policy(prefer_parallel=False)

        self._sprint_run_id = f"sprint-{int(time.time())}"

        self._sprint_tickets_map = {}

        if BudgetPolicy is not None:
            b_cfg = (
                self.control_plane.load_budget_config()
                if self.control_plane is not None
                else {}
            )

            self._budget_policy = BudgetPolicy(
                calls_limit=int(b_cfg.get("calls_limit", 28)),
                token_budget=int(b_cfg.get("token_budget", 120_000)),
            )

        if TicketBoard is not None:
            tb = TicketBoard(goal_title=task_prompt[:120], run_id=self._sprint_run_id)

            t_exp = tb.create_ticket(
                "Scout codebase symbols & citations",
                assignee_role="explorer",
                priority="high",
            )

            t_pln = tb.create_ticket(
                "Architect WBS & critical files",
                assignee_role="planner",
                priority="high",
                blocked_by=[t_exp.ticket_id],
            )

            t_spc = tb.create_ticket(
                "Design domain interfaces & assets",
                assignee_role="specialist_developer",
                priority="medium",
                blocked_by=[t_pln.ticket_id],
            )

            t_dev = tb.create_ticket(
                "Implement complete solution",
                assignee_role="senior_developer",
                priority="critical",
                blocked_by=[t_spc.ticket_id],
            )

            t_qa = tb.create_ticket(
                "Verify syntax, security & acceptance gates",
                assignee_role="qa_engineer",
                priority="high",
                blocked_by=[t_dev.ticket_id],
            )

            t_pm = tb.create_ticket(
                "Atomic disk sync & sprint sign-off",
                assignee_role="project_manager",
                priority="high",
                blocked_by=[t_qa.ticket_id],
            )

            self._ticket_board = tb

            self._sprint_tickets_map = {
                "explorer": t_exp.ticket_id,
                "planner": t_pln.ticket_id,
                "specialist_developer": t_spc.ticket_id,
                "senior_developer": t_dev.ticket_id,
                "qa_engineer": t_qa.ticket_id,
                "project_manager": t_pm.ticket_id,
            }

        self._init_office_state()

        self._office_state["status"] = "RUNNING"

        self._set_role_state(
            "project_manager",
            status="WORKING",
            progress_pct=15,
            current_task=f"Analyzing goal & selecting {selected_runbook.get('mode', 'NEXUS')}",
            overall_pct=6,
        )

        self._add_role_thought(
            "project_manager",
            f"Runbook '{selected_runbook.get('title', 'Sprint')}' initialized. {self._execution_policy['reason']}",
        )

        effective_tainted = self.tainted or _contains_untrusted_marker(task_prompt)

        graph = (
            ThoughtGraph(goal=task_prompt)
            if (deep_think and ThoughtGraph is not None)
            else None
        )

        blackboard = (
            SubconsciousBlackboard()
            if (deep_think and SubconsciousBlackboard is not None)
            else None
        )

        crash = (
            CRASHTracker(goal=task_prompt, graph=graph)
            if (deep_think and CRASHTracker is not None)
            else None
        )

        if graph is not None:
            results["thought_graph_id"] = graph.graph_id

        if self.executor is None:
            try:
                from research.service_manager import OllamaServiceManager

                sm = OllamaServiceManager.get_instance()

                if not sm.is_running(timeout=1.0):
                    ok_svc, svc_msg = sm.ensure_service_running()

                    if ok_svc:
                        self.registry.refresh_available_models()

                    elif sys.stdin.isatty() and sys.stdout.isatty():
                        self._service_offline = True

                        self._last_error = svc_msg

                        self.output_fn(f"\n❌ [Team Aborted] {svc_msg}")

                        results["error"] = svc_msg

                        return results

            except (ImportError, OSError, RuntimeError, ValueError) as exc:
                logger.debug("Ollama service preflight check failed: %s", exc)

        self.output_fn(self.get_roster_summary())

        # Collect codebase context from active project if present

        codebase_ctx = (
            self._collect_codebase_context(active_project_dir)
            if active_project_dir
            else ""
        )

        # ------------------------------------------------------------- 0. Explorer (Codebase Scout)

        ok_active_dir, base_resolved, _ = _validate_workspace_dir(active_project_dir)

        has_existing_files = (
            any(
                not f.name.startswith(".")
                and not f.name.endswith((".bak", ".candidate"))
                and _is_safe_readable_workspace_file(f, base_resolved)
                for f in base_resolved.iterdir()
            )
            if ok_active_dir and base_resolved is not None
            else False
        )

        explorer_findings = ""

        if has_existing_files:
            self._checkout_stage_ticket("explorer", "explorer")

            exp_res = self.run_code_exploration(
                query=task_prompt, project_dir=active_project_dir
            )

            explorer_findings = exp_res.get("findings", "")

            results["explorer_findings"] = explorer_findings

            results["citations"] = exp_res.get("citations", [])

            if self._service_offline or self._is_cancelled():
                self._complete_stage_ticket(
                    "explorer",
                    "explorer",
                    status="blocked",
                    comment=self._last_error or "Cancelled",
                )

                self._office_state["status"] = (
                    "CANCELLED" if self._is_cancelled() else "FAILED"
                )

                self._set_role_state(
                    "explorer",
                    status="ERROR",
                    current_task=self._last_error or "Cancelled",
                )

                results["office_state"] = self.get_office_snapshot()

                err_ret = self._last_error or "Sprint cancelled by user."

                self.output_fn(f"\n❌ [Team Aborted] {err_ret}")

                results["error"] = err_ret

                return results

            self._complete_stage_ticket(
                "explorer",
                "explorer",
                status="done",
                comment=f"Scouted {len(results['citations'])} symbol citation(s)",
                artifacts=results["citations"][:4],
            )

            if blackboard is not None and explorer_findings:
                blackboard.post(
                    "explorer",
                    "codebase_recon",
                    explorer_findings[:600],
                    confidence=0.8,
                    citations=results["citations"][:5],
                )

            if crash is not None:
                crash.record_step(
                    purpose="analysis",
                    context=f"Workspace recon across {len(results['citations'])} citation(s)",
                    thought="Mapped workspace structure and critical symbols before planning.",
                    outcome=(
                        explorer_findings[:220] or "Workspace reconnaissance complete."
                    ),
                    confidence=0.8,
                    estimated_total=6,
                    citations=results["citations"][:4],
                )

        else:
            self._complete_stage_ticket(
                "explorer",
                "explorer",
                status="done",
                comment="Greenfield workspace (skipped scan)",
            )

            self._set_role_state(
                "explorer",
                status="SKIPPED",
                progress_pct=100,
                current_task="Greenfield workspace (no existing files to scan)",
                overall_pct=18,
            )

        # ------------------------------------------------------------- 1. Project Manager & Planner (Planning)

        self._set_role_state(
            "project_manager",
            status="WORKING",
            progress_pct=45,
            current_task="Delegating architecture planning & milestones",
            overall_pct=22,
        )

        self.log_and_display_message(
            sender="project_manager",
            recipient="senior_developer",
            performative="REQUEST",
            content_preview=f"Deconstruct objective into actionable milestones: '{task_prompt[:80]}...'",
        )

        planner_findings = explorer_findings

        if summoned_by_role.get("planner") or summoned_by_role.get("project_manager"):
            lead_planners = (summoned_by_role.get("project_manager") or []) + (
                summoned_by_role.get("planner") or []
            )

            p_ctx = "\n\n".join(
                str(a.get("system_prompt") or "")[:900] for a in lead_planners[:2]
            )

            planner_findings = f"[Summoned Strategy / Architecture Role(s)]\n{p_ctx}\n\n{explorer_findings}".strip()

        self._checkout_stage_ticket("planner", "planner")

        plan_res = self.run_implementation_planning(
            task_prompt=task_prompt,
            project_dir=active_project_dir,
            exploration_findings=planner_findings,
        )

        plan_out = plan_res.get("plan", "")

        results["plan"] = plan_out

        results["critical_files"] = plan_res.get("critical_files", [])

        if (
            self._service_offline
            or self._is_cancelled()
            or (self._budget_policy is not None and self._budget_policy.paused_hold)
        ):
            paused_b = (
                self._budget_policy is not None and self._budget_policy.paused_hold
            )

            self._complete_stage_ticket(
                "planner",
                "planner",
                status="blocked",
                comment=self._last_error or "Paused/Cancelled",
            )

            self._office_state["status"] = (
                "PAUSED"
                if paused_b
                else ("CANCELLED" if self._is_cancelled() else "FAILED")
            )

            self._set_role_state(
                "planner",
                status="PAUSED" if paused_b else "ERROR",
                current_task=self._last_error or "Cancelled",
            )

            results["office_state"] = self.get_office_snapshot()

            err_ret = self._last_error or "Sprint cancelled by user."

            self.output_fn(f"\n❌ [Team Aborted] {err_ret}")

            results["error"] = err_ret

            results["paused"] = paused_b

            return results

        self._complete_stage_ticket(
            "planner",
            "planner",
            status="done",
            comment=f"WBS ready ({len(results['critical_files'])} critical files)",
            artifacts=results["critical_files"][:6],
        )

        if plan_out:
            self._update_deliverables_preview(
                plan=plan_out, critical_files=results["critical_files"]
            )

            self.output_fn(f"\n📋 [WBS Execution Plan by PM & Planner]\n{plan_out}\n")

        if blackboard is not None and plan_out:
            blackboard.post(
                "project_manager", "wbs_plan", plan_out[:700], confidence=0.82
            )

        if crash is not None:
            crash.record_step(
                purpose="decomposition",
                context=f"Domain={domain}, CriticalFiles={len(results['critical_files'])}",
                thought="Decomposed goal into sequenced milestones and verification checks.",
                outcome=(plan_out[:240] or "WBS plan prepared."),
                confidence=0.82 if plan_out else 0.55,
                estimated_total=6,
                citations=results["critical_files"][:4] or ["wbs:plan"],
            )

        # ------------------------------------------------------------- 2. Optional GraphQL Discovery

        if include_graphql or any(
            k in task_prompt.lower()
            for k in ("graphql", "schema", "api", "query", "mutation")
        ):
            self.log_and_display_message(
                sender="senior_developer",
                recipient="specialist_developer",
                performative="REQUEST",
                content_preview="Query GraphQL introspection for telemetry and schema types",
            )

            from research.graphql_agent import GraphQLClient

            ep = graphql_endpoint or os.environ.get(
                "PAI_GRAPHQL_ENDPOINT", "http://127.0.0.1:4000/graphql"
            )

            client = GraphQLClient(endpoint=ep)

            sparse_sdl = client.get_sparse_schema_summary()

            if sparse_sdl and not sparse_sdl.startswith(
                "# Schema introspection failed:"
            ):
                effective_tainted = True

                results["graphql_context"] = ingest.wrap_untrusted_envelope(
                    sparse_sdl,
                    header="GraphQL Schema Context",
                )

            else:
                results["graphql_context"] = sparse_sdl

        # ------------------------------------------------------------- 3. Domain-Adaptive Specialist Developer

        if summoned_by_role.get("specialist_developer"):
            spec_agents = summoned_by_role["specialist_developer"]

            spec_names = ", ".join(
                str(a.get("name") or a.get("id")) for a in spec_agents[:2]
            )

            spec_preview = f"Execute summoned specialist workflow: {spec_names}"

            spec_role = f"Agency Specialist: {spec_names}"

            specialist_instructions = (
                "\n\n".join(
                    str(a.get("system_prompt") or "")[:1200] for a in spec_agents[:2]
                )
                + "\n\nDeliver concrete, runnable specifications, interfaces, components, and edge-case checks grounded in your role's standards."
            )

        elif domain == "game_simulation":
            spec_preview = "Generate procedural canvas asphalt textures, CCTV CRT scanlines, and Web Audio API synthesizer"

            spec_role = "Graphics, Textures & Audio Specialist"

            specialist_instructions = (
                "Synthesize procedural assets:\n"
                "1. createProceduralAsphaltTexture() via HTML5 Canvas (dark asphalt, noise, road markings).\n"
                "2. TacticalAudio class via Web Audio API (playCannon, playMissileLaunch, playExplosion, playBeep).\n"
                "3. Monochromatic CCTV scanline and vignette overlay styles.\n"
                "Provide clean, self-contained JavaScript code."
            )

        elif domain == "security_audit":
            spec_preview = (
                "Analyze trust boundaries, injection vectors, and STRIDE failure modes"
            )

            spec_role = "Security Architecture & Adversarial Auditor"

            specialist_instructions = (
                "Conduct a deep security and resilience design analysis:\n"
                "1. Enumerate trust boundaries, untrusted input surfaces, and failure modes.\n"
                "2. Recommend minimal fail-closed guards and negative-control test cases.\n"
                "End with <verdict>CONFIRMED|REFUTED</verdict> and <confidence>0.XX</confidence>."
            )

        elif domain == "research":
            spec_preview = "Synthesize deep technical trade-offs, edge cases, and verification criteria"

            spec_role = "Principal Systems Researcher"

            specialist_instructions = (
                "Analyze architectural trade-offs from first principles:\n"
                "1. Compare competing implementation designs across correctness, latency, and complexity.\n"
                "2. Surface hidden risks and verifiable acceptance criteria.\n"
                "End with <verdict>CONFIRMED|REFUTED</verdict> and <confidence>0.XX</confidence>."
            )

        else:
            spec_preview = "Design clean interfaces, edge-case guards, and modular helper structures"

            spec_role = "Systems Architecture & Module Specialist"

            specialist_instructions = (
                "Produce concise technical design specifications for the target implementation:\n"
                "1. Specify small, single-purpose helpers, data contracts, and boundary validation.\n"
                "2. Highlight critical edge cases and error-recovery invariants.\n"
                "Provide focused specifications or helper snippets."
            )

        if (
            deep_think
            and format_role_cognitive_prompt is not None
            and blackboard is not None
        ):
            specialist_instructions = format_role_cognitive_prompt(
                role="architect",
                objective=specialist_instructions,
                graph_context=graph.retrieve_relevant_context(
                    task_prompt, top_k=5, max_chars=2500
                )
                if graph
                else "",
                blackboard_context=blackboard.format_context(max_chars=1800),
            )

        self._set_role_state(
            "specialist_developer",
            status="WORKING",
            progress_pct=35,
            current_task=spec_preview,
            overall_pct=42,
        )

        self.log_and_display_message(
            sender="senior_developer",
            recipient="specialist_developer",
            performative="REQUEST",
            content_preview=spec_preview,
        )

        spec_prompt = f"Task: {task_prompt}\nPlan: {plan_out}"

        if codebase_ctx:
            spec_prompt += f"\n\nExisting Codebase:\n{codebase_ctx[:4000]}"

        self._checkout_stage_ticket("specialist_developer", "specialist_developer")

        specialist_out = self._call_agent_persona(
            role="specialist_developer",
            system_role=spec_role,
            instructions=specialist_instructions
            + "\n(Optional: if blocked on another specialist/architect detail, add '[CONSULT: planner] <question>'.)",
            user_prompt=spec_prompt,
            timeout=180.0,
        )

        if specialist_out:
            spec_peer_req = self._extract_peer_consult_request(specialist_out)

            if (
                spec_peer_req
                and spec_peer_req[0] != "specialist_developer"
                and not self._is_cancelled()
            ):
                peer_r, peer_q = spec_peer_req

                peer_ans = self.consult_teammate(
                    sender_role="specialist_developer",
                    recipient_role=peer_r,
                    topic=peer_q,
                    context=f"Task: {task_prompt}\n{specialist_out[:2500]}",
                )

                if peer_ans:
                    specialist_out = f"{specialist_out}\n\n[Peer Consultation from {peer_r}]:\n{peer_ans}".strip()

        results["specialist_assets"] = specialist_out

        if specialist_out:
            self._update_deliverables_preview(specialist_assets=specialist_out)

        if self._service_offline or (
            self._budget_policy is not None and self._budget_policy.paused_hold
        ):
            paused_b = (
                self._budget_policy is not None and self._budget_policy.paused_hold
            )

            self._complete_stage_ticket(
                "specialist_developer",
                "specialist_developer",
                status="blocked",
                comment=self._last_error,
            )

            self._office_state["status"] = "PAUSED" if paused_b else "FAILED"

            self._set_role_state(
                "specialist_developer",
                status="PAUSED" if paused_b else "ERROR",
                current_task=self._last_error,
            )

            results["office_state"] = self.get_office_snapshot()

            self.output_fn(f"\n❌ [Team Aborted] {self._last_error}")

            results["error"] = self._last_error

            results["paused"] = paused_b

            return results

        self._complete_stage_ticket(
            "specialist_developer",
            "specialist_developer",
            status="done",
            comment=f"{domain} specifications complete ({len(specialist_out):,} chars)"
            if specialist_out
            else "Escalated to Senior Developer",
        )

        if specialist_out:
            spec_parsed = (
                extract_structured_verdict(specialist_out)
                if extract_structured_verdict
                else {"confidence": 0.78}
            )

            if blackboard is not None:
                blackboard.post(
                    "specialist_developer",
                    f"{domain}_spec",
                    specialist_out[:700],
                    confidence=spec_parsed.get("confidence", 0.78),
                )

            if crash is not None:
                crash.record_step(
                    purpose="hypothesis",
                    context=f"Specialist ({domain})",
                    thought="Formulated domain-specific design constraints and assets.",
                    outcome=specialist_out[:240],
                    confidence=spec_parsed.get("confidence", 0.78),
                    estimated_total=6,
                )

            self._set_role_state(
                "specialist_developer",
                status="DONE",
                progress_pct=100,
                current_task=f"Delivered {domain} specifications",
                overall_pct=55,
            )

            self._add_role_thought(
                "specialist_developer",
                f"Completed {spec_role} specs ({len(specialist_out):,} chars).",
            )

            self.log_and_display_message(
                sender="specialist_developer",
                recipient="senior_developer",
                performative="INFORM",
                content_preview=f"Delivered {domain} specifications and components ({len(specialist_out):,} chars)",
            )

        else:
            self._set_role_state(
                "specialist_developer",
                status="DONE",
                progress_pct=100,
                current_task="Escalated specs directly to Senior Developer",
                overall_pct=52,
            )

            self.log_and_display_message(
                sender="specialist_developer",
                recipient="senior_developer",
                performative="REJECT",
                content_preview="No specialist output generated; escalating directly to Senior Developer",
            )

        # ------------------------------------------------------------- 4. Senior Developer (Core Synthesis)

        self._set_role_state(
            "senior_developer",
            status="WORKING",
            progress_pct=35,
            current_task="Synthesizing complete implementation files",
            overall_pct=60,
        )

        self.log_and_display_message(
            sender="project_manager",
            recipient="senior_developer",
            performative="REQUEST",
            content_preview="Synthesize complete, runnable source files based on plan, deep reasoning context, and specialist specs",
        )

        coder_context = (
            format_nexus_handoff(
                from_role=f"Planner & {spec_role}",
                to_role="Senior Software Engineer",
                phase=f"{selected_runbook.get('mode', 'NEXUS-Sprint')} / Build",
                objective=task_prompt,
                current_state=f"Plan:\n{plan_out[:900]}\n\nSpecialist Assets:\n{specialist_out[:900]}",
                relevant_files=results.get("critical_files") or [],
                acceptance_criteria=selected_runbook.get("checklist") or [],
                learned_skills_context=effective_skills_ctx,
            )
            + "\n\n"
            if format_nexus_handoff is not None
            else (
                f"Goal:\n{task_prompt}\n\n"
                f"Plan:\n{plan_out}\n\n"
                f"Specialist Assets:\n{specialist_out[:1200]}...\n\n"
            )
        )

        if blackboard is not None:
            bb_txt = blackboard.format_context(max_chars=2200)

            if bb_txt:
                coder_context += f"{bb_txt}\n\n"

        if results.get("critical_files"):
            coder_context += (
                f"Critical Files: {', '.join(results['critical_files'])}\n\n"
            )

        if results.get("citations"):
            coder_context += (
                "Code Citations:\n" + "\n".join(results["citations"][:10]) + "\n\n"
            )

        if ok_active_dir and base_resolved is not None:
            existing = [
                f.name
                for f in sorted(base_resolved.iterdir())
                if not f.name.startswith(".")
                and not f.name.endswith((".bak", ".candidate"))
                and _is_safe_readable_workspace_file(f, base_resolved)
            ]

            coder_context += f"Active Project Dir: {base_resolved}\nExisting Files: {', '.join(existing)}\n"

            if codebase_ctx:
                coder_context += f"\n{codebase_ctx}\n"

        coder_instructions = (
            "Write the complete, runnable code to fulfill the project.\n"
            "If multiple files are required (e.g. script.js, index.html, style.css, or Python modules), format each with markdown code blocks:\n"
            "### File: filename.ext\n```language\n...complete code...\n```\n"
            + (
                "Ensure the game is playable, all event listeners are registered, and user controls respond immediately."
                if domain == "game_simulation"
                else "Ensure clean modular structure, explicit error handling, and verifiable logic."
            )
            + "\nIf you need domain asset/UI or architecture help, add `[CONSULT: specialist_developer] <request>` or `[CONSULT: planner] <request>`."
        )

        self._checkout_stage_ticket("senior_developer", "senior_developer")

        code_out = self._call_agent_persona(
            role="senior_developer",
            system_role="Principal Software Engineer & Core Architect",
            instructions=coder_instructions,
            user_prompt=coder_context,
            timeout=300.0,
        )

        if code_out:
            dev_peer_req = self._extract_peer_consult_request(code_out)

            if (
                dev_peer_req
                and dev_peer_req[0] != "senior_developer"
                and not self._is_cancelled()
            ):
                peer_r, peer_q = dev_peer_req

                peer_ans = self.consult_teammate(
                    sender_role="senior_developer",
                    recipient_role=peer_r,
                    topic=peer_q,
                    context=f"Task: {task_prompt}\n{code_out[:2500]}",
                )

                if peer_ans:
                    code_out = f"{code_out}\n\n{peer_ans}".strip()

        if self._service_offline or (
            self._budget_policy is not None and self._budget_policy.paused_hold
        ):
            paused_b = (
                self._budget_policy is not None and self._budget_policy.paused_hold
            )

            self._complete_stage_ticket(
                "senior_developer",
                "senior_developer",
                status="blocked",
                comment=self._last_error,
            )

            self._office_state["status"] = "PAUSED" if paused_b else "FAILED"

            self._set_role_state(
                "senior_developer",
                status="PAUSED" if paused_b else "ERROR",
                current_task=self._last_error,
            )

            results["office_state"] = self.get_office_snapshot()

            self.output_fn(f"\n❌ [Team Aborted] {self._last_error}")

            results["error"] = self._last_error

            results["paused"] = paused_b

            return results

        if not code_out or not code_out.strip():
            err_detail = (
                self._last_error
                or "Senior Developer did not produce runnable source files."
            )

            self._complete_stage_ticket(
                "senior_developer",
                "senior_developer",
                status="blocked",
                comment=err_detail,
            )

            self._office_state["status"] = (
                "CANCELLED" if self._is_cancelled() else "FAILED"
            )

            self._set_role_state(
                "senior_developer", status="ERROR", current_task=err_detail
            )

            self.log_and_display_message(
                sender="senior_developer",
                recipient="project_manager",
                performative="REJECT",
                content_preview=f"Code synthesis failed: {err_detail}",
            )

            results["office_state"] = self.get_office_snapshot()

            self.output_fn(f"\n❌ [Team Aborted] {err_detail}")

            results["error"] = err_detail

            return results

        # ------------------------------------------------------------- 5 & 6. Multi-Round Objective Verify + QA + Self-Healing Debug

        rounds_cap = max(1, min(5, int(max_quality_rounds)))

        qa_out = ""

        verdict_pass = False

        code_blocks = self._extract_code_blocks(code_out)

        self._complete_stage_ticket(
            "senior_developer",
            "senior_developer",
            status="done",
            comment=f"Synthesized {len(code_blocks)} artifact(s)",
            artifacts=[bf for bf, _ in code_blocks[:8]],
        )

        self._set_role_state(
            "senior_developer",
            status="DONE",
            progress_pct=100,
            current_task=f"Synthesized {len(code_blocks)} artifact(s)",
            overall_pct=74,
        )

        for bf, _ in code_blocks[:8]:
            self._set_role_state("senior_developer", artifact=bf)

        self._add_role_thought(
            "senior_developer",
            f"Synthesized {len(code_blocks)} file block(s) ready for QA verification.",
        )

        obj_report = self._run_verification_harness(
            code_blocks, active_project_dir=active_project_dir
        )

        obj_ok, obj_issues = bool(obj_report["passed"]), list(obj_report["issues"])

        results["objective_checks"] = {"passed": obj_ok, "issues": obj_issues}

        results["verification_report"] = obj_report

        self._checkout_stage_ticket("qa_engineer", "qa_engineer")

        for round_idx in range(1, rounds_cap + 1):
            results["quality_rounds"] = round_idx

            self._set_role_state(
                "qa_engineer",
                status="WORKING",
                progress_pct=min(90, 30 + round_idx * 25),
                current_task=f"Round {round_idx}: Auditing {len(code_blocks)} file(s) & objective checks",
                overall_pct=80,
            )

            self.log_and_display_message(
                sender="senior_developer",
                recipient="qa_engineer",
                performative="INFORM",
                content_preview=f"Round {round_idx}: Deliver candidate artifacts ({len(code_blocks)} block(s)) for QA & objective audit",
            )

            qa_focus = (
                "2. Playability audit: Verify mouse aiming, raycasting, weapon controls, and entity collision.\n"
                if domain == "game_simulation"
                else "2. Architectural & edge-case audit: Verify error handling, security boundaries, and acceptance criteria.\n"
            )

            qa_system_role = "Lead QA Engineer & Reality Checker"

            qa_summoned_extra = ""

            if summoned_by_role.get("qa_engineer"):
                qa_ags = summoned_by_role["qa_engineer"]

                qa_system_role = ", ".join(
                    str(a.get("name") or a.get("id")) for a in qa_ags[:2]
                )

                qa_summoned_extra = "\n\nSummoned Audit Criteria:\n" + "\n".join(
                    str(a.get("system_prompt") or "")[:900] for a in qa_ags[:2]
                )

            qa_instructions = (
                "Perform comprehensive code review and automated quality assurance:\n"
                "1. Syntax and structure check (unclosed braces, undefined functions, missing IDs/imports).\n"
                + qa_focus
                + "3. State your verdict clearly: 'VERDICT: PASS' or 'VERDICT: REVISE' with details in 2-3 sentences."
                + qa_summoned_extra
            )

            qa_prompt = (
                f"Task: {task_prompt}\nCandidate Code Summary:\n{code_out[:1800]}"
            )

            if not obj_ok:
                qa_prompt += "\n\nObjective Syntax Issues Detected:\n- " + "\n- ".join(
                    obj_issues
                )

            if codebase_ctx:
                qa_prompt += f"\n\nBaseline Codebase:\n{codebase_ctx[:2000]}"

            qa_out = self._call_agent_persona(
                role="qa_engineer",
                system_role=qa_system_role,
                instructions=qa_instructions,
                user_prompt=qa_prompt,
                timeout=180.0,
            )

            results["qa_verdict"] = qa_out

            if qa_out:
                self._update_deliverables_preview(qa_verdict=qa_out)

            if self._service_offline:
                self._office_state["status"] = "FAILED"

                self._set_role_state(
                    "qa_engineer", status="ERROR", current_task=self._last_error
                )

                results["office_state"] = self.get_office_snapshot()

                self.output_fn(f"\n❌ [Team Aborted] {self._last_error}")

                results["error"] = self._last_error

                return results

            qa_wants_pass = "pass" in qa_out.lower() and "revise" not in qa_out.lower()

            verdict_pass = bool(code_out.strip()) and qa_wants_pass and obj_ok

            self._set_role_state(
                "qa_engineer",
                status="DONE" if verdict_pass else "WORKING",
                progress_pct=100 if verdict_pass else 65,
                current_task=f"Round {round_idx} verdict: {'PASS' if verdict_pass else 'REVISE'}",
                overall_pct=88 if verdict_pass else 84,
            )

            self._add_role_thought(
                "qa_engineer",
                f"Round {round_idx}: obj_ok={obj_ok}, verdict={'PASS' if verdict_pass else 'REVISE'}.",
            )

            if crash is not None:
                crash.record_step(
                    purpose="verification" if round_idx == 1 else "revision",
                    context=f"QA Round {round_idx}/{rounds_cap}",
                    thought=f"Objective check passed={obj_ok}; QA verdict={'PASS' if verdict_pass else 'REVISE'}.",
                    outcome=(qa_out[:240] or "QA evaluation recorded."),
                    confidence=0.88 if verdict_pass else 0.45,
                    estimated_total=6,
                    revises_step=(
                        crash.steps[-1].step_number
                        if round_idx > 1 and crash.steps
                        else None
                    ),
                    revision_reason="Address QA / syntax issues"
                    if round_idx > 1
                    else None,
                )

            self.log_and_display_message(
                sender="qa_engineer",
                recipient="project_manager",
                performative="ACCEPT" if verdict_pass else "REJECT",
                content_preview=f"Round {round_idx} audit verdict: {'PASS - Verified' if verdict_pass else 'REVISE - Issues detected'}",
            )

            if verdict_pass:
                break

            should_debug = (not obj_ok) or any(
                term in qa_out.lower()
                for term in ("revise", "fail", "error", "missing", "broken", "syntax")
            )

            if (
                not enable_auto_debug
                or not should_debug
                or self._service_offline
                or round_idx >= rounds_cap
            ):
                if enable_auto_debug and should_debug and not self._service_offline:
                    self.output_fn(
                        "\n🐛 [QA Issue Detected - Engaging Autonomous Debug Specialist]"
                    )

                    debug_res = self.run_debug_workflow(
                        bug_description=f"QA/Objective Audit flagged: {('; '.join(obj_issues) + ' | ') if obj_issues else ''}{qa_out[:300]}",
                        project_dir=active_project_dir,
                        tainted=effective_tainted,
                    )

                    results["debug_report"] = debug_res

                    if debug_res.get("code_updates"):
                        results["code_updates"].update(debug_res["code_updates"])

                    if debug_res.get("sync_errors"):
                        results["sync_errors"].update(debug_res["sync_errors"])

                break

            # Run autonomous debug cycle and re-evaluate in next quality round only if fix produced new code

            self.output_fn(
                f"\n🐛 [Round {round_idx} QA/Objective Issue - Engaging Autonomous Debug Specialist]"
            )

            debug_res = self.run_debug_workflow(
                bug_description=f"Round {round_idx} Audit flagged: {('; '.join(obj_issues) + ' | ') if obj_issues else ''}{qa_out[:300]}",
                project_dir=active_project_dir,
                tainted=effective_tainted,
            )

            results["debug_report"] = debug_res

            if debug_res.get("code_updates"):
                results["code_updates"].update(debug_res["code_updates"])

            if debug_res.get("sync_errors"):
                results["sync_errors"].update(debug_res["sync_errors"])

            fix_text = str(debug_res.get("fix", "")).strip()

            if not fix_text or fix_text == code_out:
                break

            fix_blocks = self._extract_code_blocks(fix_text)

            if not fix_blocks or fix_blocks == code_blocks:
                break

            code_out = fix_text

            code_blocks = fix_blocks

            obj_ok, obj_issues = self._objective_verify_code_blocks(code_blocks)

            results["objective_checks"] = {"passed": obj_ok, "issues": obj_issues}

        if crash is not None:
            crash.record_step(
                purpose="synthesis",
                context="Final workflow sign-off",
                thought="Compiled all agent outputs, QA rounds, and disk synchronization plan.",
                outcome=f"Completed in {results['quality_rounds']} quality round(s); verdict_pass={verdict_pass}.",
                confidence=0.9 if verdict_pass else 0.7,
                estimated_total=6,
                is_final_step=True,
                citations=results["critical_files"][:4] or ["synthesis:final"],
            )

            results["crash_summary"] = crash.get_summary()

        if blackboard is not None:
            results["blackboard_insights"] = blackboard.query(limit=12)

        if graph is not None and RadialExplorer is not None:
            ok_leaves, _, _ = RadialExplorer.verify_zero_incomplete_leaves(graph)

            results["zero_incomplete_leaves"] = ok_leaves

        # ------------------------------------------------------------- 7. Project Manager Disk Sync

        self._complete_stage_ticket(
            "qa_engineer",
            "qa_engineer",
            status="done" if verdict_pass else "in_review",
            comment=f"QA completed after {results['quality_rounds']} round(s); pass={verdict_pass}",
        )

        self._checkout_stage_ticket("project_manager", "project_manager")

        self._set_role_state(
            "project_manager",
            status="WORKING",
            progress_pct=85,
            current_task="Final sign-off & atomic project file sync",
            overall_pct=96,
        )

        if not results.get("debug_report"):
            dbg_role = (self._office_state.get("roles") or {}).get("debugger", {})

            if dbg_role.get("status") == "WAITING":
                self._set_role_state(
                    "debugger",
                    status="SKIPPED",
                    progress_pct=100,
                    current_task="Not needed (QA passed cleanly)",
                )

        if ok_active_dir and active_project_dir is not None and code_out:
            for fname, body in code_blocks:
                ok_sync, sync_msg = self._safe_sync_file(
                    active_project_dir,
                    fname,
                    body,
                    verdict_pass=verdict_pass,
                    tainted=effective_tainted,
                )

                if ok_sync:
                    results["code_updates"][fname] = body

                    self._set_role_state("project_manager", artifact=fname)

                else:
                    results["sync_errors"][fname] = sync_msg

        if (
            SkillDistiller is not None
            and results["code_updates"]
            and not self._service_offline
        ):
            try:
                distiller = _get_default_skill_distiller()

                learned = (
                    distiller.learn_from_sprint(
                        task_prompt=task_prompt,
                        code_updates=results["code_updates"],
                        qa_verdict=qa_out,
                        plan=plan_out,
                        workspace_dir=str(active_project_dir or ""),
                    )
                    if distiller is not None
                    else None
                )

                if learned is not None:
                    results["learned_skill"] = {
                        "skill_id": learned.skill_id,
                        "name": learned.name,
                        "usage_count": learned.usage_count,
                    }

            except (OSError, RuntimeError, ValueError) as exc:
                logger.debug("Optional skill learning step failed: %s", exc)

        self._complete_stage_ticket(
            "project_manager",
            "project_manager",
            status="done",
            comment=f"Approved & synced {len(results['code_updates'])} file(s)",
            artifacts=list(results["code_updates"].keys())[:8],
        )

        if (
            self._persist_para_memory
            and self.control_plane is not None
            and not self._service_offline
        ):
            try:
                proj_label = (
                    Path(active_project_dir).name
                    if active_project_dir
                    else "default_workspace"
                )

                summary_line = (
                    f"Sprint completed ({selected_runbook.get('mode', 'Sprint')}): "
                    f"{task_prompt[:120]} -> {len(results['code_updates'])} file(s), QA pass={verdict_pass}"
                )

                self.control_plane.para.save_entry(
                    "daily", "sprint_log", summary_line, author_role="project_manager"
                )

                self.control_plane.para.save_entry(
                    "projects", proj_label, summary_line, author_role="project_manager"
                )

            except (OSError, RuntimeError, ValueError) as exc:
                logger.warning(
                    "Failed to persist sprint summary to PARA memory: %s", exc
                )

        if self._ticket_board is not None:
            results["tickets"] = self._ticket_board.snapshot()

        if self._budget_policy is not None:
            results["budget"] = self._budget_policy.snapshot()

        self.log_and_display_message(
            sender="project_manager",
            recipient="user",
            performative="INFORM",
            content_preview="Sprint release approved and deployed. Active project files ready for execution.",
        )

        self._set_role_state(
            "qa_engineer",
            status="DONE",
            progress_pct=100,
        )

        self._set_role_state(
            "project_manager",
            status="DONE",
            progress_pct=100,
            current_task=f"Completed ({len(results['code_updates'])} synced file(s))",
            overall_pct=100,
        )

        self._office_state["status"] = "COMPLETED"

        self._office_state["active_role"] = "project_manager"

        self._emit_office_state()

        results["office_state"] = self.get_office_snapshot()

        return results

    def run_summoned_agent_panel(
        self,
        task_prompt: str,
        summoned_agents: list[dict[str, Any]],
        context_prompt: str = "",
        learned_skills_context: str = "",
        max_agents: int = 3,
    ) -> dict[str, Any]:
        """Executes a sequential collaborative panel directly in Chat for 2+ @mentioned Agency roles."""
        role_order = {
            "project_manager": 0,
            "planner": 1,
            "specialist_developer": 2,
            "qa_engineer": 3,
            "debugger": 3,
        }
        ordered = sorted(
            summoned_agents[:max_agents],
            key=lambda a: role_order.get(
                str(a.get("nexus_role") or "specialist_developer"), 2
            ),
        )
        if not ordered:
            return {
                "success": False,
                "response": "",
                "messages": [],
                "summoned_agents": [],
            }

        prior_outputs: list[tuple[str, str]] = []
        self._service_offline = False
        self._last_error = ""

        for idx, ag in enumerate(ordered):
            handle = str(ag.get("short_alias") or ag.get("id"))
            ag_name = str(ag.get("name") or handle)
            slot = str(ag.get("nexus_role") or "specialist_developer")
            is_last = idx == len(ordered) - 1
            is_qa = slot in ("qa_engineer", "debugger")

            handoff_block = ""
            if prior_outputs and format_nexus_handoff is not None:
                prev_name, prev_text = prior_outputs[-1]
                handoff_block = format_nexus_handoff(
                    from_role=prev_name,
                    to_role=ag_name,
                    phase="Panel Build / Critique"
                    if not is_last
                    else "Final Synthesis / Gate",
                    objective=task_prompt,
                    current_state=prev_text[:1100],
                    acceptance_criteria=[
                        "Apply your role's concrete methodology cleanly",
                        "Eliminate placeholders and verify completeness"
                        if is_last
                        else "Produce clear actionable specs for the next specialist",
                    ],
                    learned_skills_context=learned_skills_context if is_last else "",
                )
            elif prior_outputs:
                handoff_block = f"Previous specialist ({prior_outputs[-1][0]}) output:\n{prior_outputs[-1][1][:1100]}"

            role_instructions = f"{str(ag.get('system_prompt') or '')}\n\n" + (
                "Review all prior specialist outputs rigorously, address any gaps, and deliver the COMPLETE, cohesive final deliverable honoring the user's request cleanly."
                if is_last and not is_qa
                else (
                    "Perform your specialized verification/security audit across the prior output, fix any flaws directly, and present both the verified deliverable and concise audit findings."
                    if is_last and is_qa
                    else "Contribute your specialist domain analysis, architecture, or assets clearly so the next agent can build directly on it."
                )
            )
            if idx == 0:
                self.log_and_display_message(
                    sender="project_manager",
                    recipient=slot,
                    performative="REQUEST",
                    content_preview=f"Engage @{handle} ({ag_name}) on: '{task_prompt[:75]}'",
                )
            else:
                self.log_and_display_message(
                    sender=str(
                        ordered[idx - 1].get("nexus_role") or "specialist_developer"
                    ),
                    recipient=slot,
                    performative="INFORM",
                    content_preview=f"NEXUS Handoff -> @{handle} ({ag_name})",
                )

            usr_p = (
                f"User Request:\n{task_prompt}\n"
                + (
                    f"\nWorkspace/Chat Context:\n{context_prompt[:1800]}\n"
                    if context_prompt
                    else ""
                )
                + (f"\n{handoff_block}\n" if handoff_block else "")
            )
            out = self._call_agent_persona(
                role=slot,
                system_role=ag_name,
                instructions=role_instructions,
                user_prompt=usr_p,
                timeout=180.0,
            )
            if self._service_offline:
                return {
                    "success": False,
                    "error": self._last_error,
                    "response": "",
                    "messages": [],
                }
            prior_outputs.append((f"@{handle} ({ag_name})", out.strip()))

        fipa_events = [
            {
                "sender": m.sender_role,
                "recipient": m.recipient_role,
                "performative": m.performative,
                "content": m.content,
                "timestamp": m.timestamp,
            }
            for m in getattr(self, "conversation_log", [])
        ]

        final_agent_label, final_reply = prior_outputs[-1]
        handoff_summary = "\n\n".join(
            f"**{lbl}**:\n{txt[:700]}" for lbl, txt in prior_outputs[:-1]
        )
        return {
            "success": True,
            "response": final_reply,
            "thinking": (
                f"Multi-Agent @Mention Panel ({len(ordered)} specialists: "
                + " -> ".join(lbl for lbl, _ in prior_outputs)
                + ")\n\n"
                + handoff_summary
            ).strip(),
            "messages": fipa_events,
            "summoned_agents": [
                {
                    "id": a.get("id"),
                    "short_alias": a.get("short_alias") or a.get("id"),
                    "name": a.get("name"),
                    "division": a.get("division"),
                    "nexus_role": a.get("nexus_role"),
                }
                for a in ordered
            ],
        }
