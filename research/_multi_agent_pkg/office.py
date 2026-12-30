"""Office state, peer consultation, and persona execution mixin for ``MultiAgentTeam``."""

from __future__ import annotations

import contextlib
import io
import logging
import os
import re
import sys
import time
from collections.abc import Callable
from typing import Any

from research._multi_agent_pkg.policy import (
    AgentMessage,
    BudgetPolicy,
    OfficeControlPlane,
    TeamRoleModelRegistry,
    TicketBoard,
    ToolBroker,
    ToolRequest,
    _has_usable_cloud_models,
    _is_cloud_model_name,
    _is_internet_allowed_safely,
    assess_team_execution_policy,
    get_role_agent_card,
)

logger = logging.getLogger("pai.multi_agent")


class _MultiAgentOfficeMixin:
    """
    Coordinates an autonomous software engineering team adhering to FIPA-ACL.
    Enforces multi-model specializations and auto-switching across distinct roles.
    """

    _ASCII_FALLBACK_MAP = {
        "👔": "[PM]",
        "🔍": "[EXPLORE]",
        "📐": "[PLAN]",
        "💻": "[DEV]",
        "🎨": "[UI]",
        "🧪": "[QA]",
        "🐛": "[DEBUG]",
        "🤖": "[BOT]",
        "👤": "[USER]",
        "🚀": "[*]",
        "📋": "[PLAN]",
        "✅": "[OK]",
        "⚠️": "[WARN]",
        "⚠": "[WARN]",
        "🔄": "[SWITCH]",
        "❌": "[FAIL]",
        "🔌": "[MCP]",
        "💡": "[TIP]",
        "📁": "[DIR]",
        "┌": "+",
        "├": "+",
        "└": "+",
        "─": "-",
        "│": "|",
        "•": "*",
        "──": "--",
        "══": "==",
        "═": "=",
    }

    @classmethod
    def _safe_text(cls, text: str, encoding: str | None = None) -> str:

        enc = encoding or getattr(sys.stdout, "encoding", None) or "utf-8"
        try:
            text.encode(enc)
            return text
        except (UnicodeEncodeError, LookupError):
            sanitized = text
            for src, dst in cls._ASCII_FALLBACK_MAP.items():
                sanitized = sanitized.replace(src, dst)
            try:
                return sanitized.encode(enc, errors="replace").decode(
                    enc, errors="replace"
                )
            except LookupError:
                return sanitized.encode("ascii", errors="replace").decode(
                    "ascii", errors="replace"
                )

    @classmethod
    def _make_safe_output(
        cls, raw_fn: Callable[[str], None] | None
    ) -> Callable[[str], None]:
        fn = raw_fn or print

        def _safe_emit(msg: str = "") -> None:
            text = str(msg)
            if fn is print:
                fn(cls._safe_text(text))
                return
            try:
                fn(text)
            except UnicodeEncodeError:
                fn(cls._safe_text(text, encoding="ascii"))

        return _safe_emit

    def __init__(
        self,
        model_name: str | None = None,
        executor: Callable[[list[str]], int] | None = None,
        output_fn: Callable[[str], None] | None = None,
        color_enabled: bool = False,
        broker: ToolBroker | None = None,
        confirm: Callable[[ToolRequest], bool] | None = None,
        tainted: bool = False,
        event_callback: Callable[[dict[str, Any]], None] | None = None,
        allow_cloud_fallback: bool | None = None,
        cancel_event: Any | None = None,
        control_plane: Any | None = None,
        registry: TeamRoleModelRegistry | None = None,
    ):
        self.registry = (
            registry
            if registry is not None
            else TeamRoleModelRegistry(model_override=model_name)
        )
        self.executor = executor
        self.output_fn = self._make_safe_output(output_fn)
        self.color_enabled = color_enabled
        self.broker = broker
        self.confirm = confirm
        self.tainted = bool(tainted)
        self.event_callback = event_callback
        self.allow_cloud_fallback = allow_cloud_fallback
        self.cancel_event = cancel_event
        self.control_plane = control_plane or (
            OfficeControlPlane() if OfficeControlPlane is not None else None
        )
        self._persist_para_memory = (control_plane is not None) or (
            self.executor is None
        )
        self._ticket_board = TicketBoard() if TicketBoard is not None else None
        b_cfg = (
            self.control_plane.load_budget_config()
            if self.control_plane is not None
            else {}
        )
        self._budget_policy = (
            BudgetPolicy(
                calls_limit=int(b_cfg.get("calls_limit", 28)),
                token_budget=int(b_cfg.get("token_budget", 120_000)),
            )
            if BudgetPolicy is not None
            else None
        )
        self._sprint_run_id = ""
        self._sprint_tickets_map: dict[str, str] = {}
        self.conversation_log: list[AgentMessage] = []
        self._msg_counter = 0
        self._handoff_seq = 0
        self._service_offline = False
        self._last_error = ""
        self._last_loaded_local_model = ""
        self._execution_policy = assess_team_execution_policy(prefer_parallel=False)
        self._init_office_state()

    def _is_cancelled(self) -> bool:

        ev = getattr(self, "cancel_event", None)

        if ev is None:
            return False

        try:
            if callable(ev):
                return bool(ev())

            if hasattr(ev, "is_set"):
                return bool(ev.is_set())

        except Exception as exc:
            logger.warning("Cancellation check failed; treating run as active: %s", exc)

        return False

    def _init_office_state(self) -> None:
        org_roster: dict[str, dict[str, Any]] = {}
        if self.control_plane is not None:
            try:
                org_roster = self.control_plane.load_org_roster()
            except Exception:
                org_roster = {}
        roles_dict: dict[str, dict[str, Any]] = {}
        for role_id, title in TeamRoleModelRegistry.ROLE_TITLES.items():
            org_meta = org_roster.get(role_id, {})
            lifecycle = str(org_meta.get("lifecycle_state") or "active")
            roles_dict[role_id] = {
                "role": role_id,
                "title": str(org_meta.get("title") or title),
                "badge": str(org_meta.get("badge") or ""),
                "icon": TeamRoleModelRegistry.ROLE_ICONS.get(role_id, "🤖"),
                "status": "PAUSED" if lifecycle == "paused" else "WAITING",
                "progress_pct": 0,
                "assigned_model": self.registry.role_models.get(role_id, "auto"),
                "actual_model_used": "",
                "cloud_fallback_used": False,
                "current_task": "Paused via Org Control Plane"
                if lifecycle == "paused"
                else "Waiting for assignment",
                "thoughts": [],
                "artifacts": [],
                "started_at": None,
                "finished_at": None,
                "reports_to": org_meta.get("reports_to"),
                "charter": str(org_meta.get("charter") or ""),
                "desired_skills": list(org_meta.get("desired_skills") or []),
                "lifecycle_state": lifecycle,
                "custom": False,
                "active_ticket": "",
            }
        for role_id, org_meta in org_roster.items():
            if role_id in roles_dict:
                continue
            lifecycle = str(org_meta.get("lifecycle_state") or "active")
            roles_dict[role_id] = {
                "role": role_id,
                "title": str(
                    org_meta.get("title") or role_id.replace("_", " ").title()
                ),
                "badge": str(org_meta.get("badge") or "Specialist"),
                "icon": "✨",
                "status": "PAUSED" if lifecycle == "paused" else "WAITING",
                "progress_pct": 0,
                "assigned_model": self.registry.role_models.get(
                    "specialist_developer", "auto"
                ),
                "actual_model_used": "",
                "cloud_fallback_used": False,
                "current_task": "Paused via Org Control Plane"
                if lifecycle == "paused"
                else "Hired on roster (standby)",
                "thoughts": [],
                "artifacts": [],
                "started_at": None,
                "finished_at": None,
                "reports_to": org_meta.get("reports_to") or "project_manager",
                "charter": str(org_meta.get("charter") or ""),
                "desired_skills": list(org_meta.get("desired_skills") or []),
                "lifecycle_state": lifecycle,
                "custom": bool(org_meta.get("custom", True)),
                "active_ticket": "",
            }
        self._office_state: dict[str, Any] = {
            "status": "IDLE",
            "overall_progress_pct": 0,
            "active_role": "project_manager",
            "current_handoff": None,
            "execution_policy": dict(self._execution_policy),
            "roles": roles_dict,
            "deliverables": {},
            "tickets": self._ticket_board.snapshot()
            if self._ticket_board is not None
            else {"goal_title": "", "total": 0, "counts": {}, "tickets": []},
            "budget": self._budget_policy.snapshot()
            if self._budget_policy is not None
            else {},
            "org_chart": org_roster,
            "updated_at": time.time(),
        }

    def _sync_control_plane_state(self) -> None:

        st = getattr(self, "_office_state", None)

        if not isinstance(st, dict):
            return

        if self._ticket_board is not None:
            t_snap = self._ticket_board.snapshot()

            st["tickets"] = t_snap

            active_by_role: dict[str, str] = {}

            for tk in t_snap.get("tickets") or []:
                owner = tk.get("checked_out_by") or tk.get("checkout_owner")

                if tk.get("status") == "in_progress" and owner:
                    active_by_role[str(owner)] = str(tk.get("ticket_id") or "")

            for r_id, r_obj in (st.get("roles") or {}).items():
                r_obj["active_ticket"] = active_by_role.get(r_id, "")

        if self._budget_policy is not None:
            st["budget"] = self._budget_policy.snapshot()

        if self.control_plane is not None:
            try:
                st["org_chart"] = self.control_plane.load_org_roster()

            except (OSError, RuntimeError, ValueError) as exc:
                logger.debug("Failed to load org roster for office state: %s", exc)

    def _update_deliverables_preview(self, **fields: Any) -> None:
        deliv = self._office_state.setdefault("deliverables", {})
        for k, v in fields.items():
            if v is not None and v != "" and v != [] and v != {}:
                deliv[k] = v
        self._emit_office_state()

    def consult_teammate(
        self,
        sender_role: str,
        recipient_role: str,
        topic: str,
        context: str = "",
        performative: str = "REQUEST",
        timeout: float = 150.0,
    ) -> str:
        """Allow any agent role to consult or escalate work directly to any peer role."""
        target = TeamRoleModelRegistry.resolve_role(recipient_role) or recipient_role
        if target not in TeamRoleModelRegistry.ROLE_TITLES:
            return ""
        sender = TeamRoleModelRegistry.resolve_role(sender_role) or sender_role
        target_title = TeamRoleModelRegistry.ROLE_TITLES[target]
        card = get_role_agent_card(target)

        self.log_and_display_message(
            sender=sender,
            recipient=target,
            performative=performative,
            content_preview=topic[:120],
        )
        self._add_role_thought(sender, f"Asked {target_title}: {topic[:140]}")
        self._set_role_state(
            target,
            status="WORKING",
            progress_pct=55,
            current_task=f"Peer assist for {sender}: {topic[:90]}",
        )
        peer_instructions = (
            f"You are the {target_title} collaborating directly with '{sender}'.\n"
            f"Policy scope: {'Read-only advisor' if card.get('mcp_read_only') else 'Workspace engineer (may output ### File: blocks)'}.\n"
            "Give a concrete, actionable answer or fix to resolve their request cleanly.\n"
            "Only if you genuinely need another teammate's input, mention '[CONSULT: role_name] question'."
        )
        peer_prompt = f"Incoming Peer Request from {sender}:\n{topic}\n\n" + (
            f"Shared Context:\n{context[:4500]}\n" if context else ""
        )
        reply = self._call_agent_persona(
            role=target,
            system_role=target_title,
            instructions=peer_instructions,
            user_prompt=peer_prompt,
            timeout=timeout,
        )
        if self._service_offline or self._is_cancelled():
            self._set_role_state(
                target, status="ERROR", current_task=self._last_error or "Interrupted"
            )
            return ""
        self._set_role_state(
            target,
            status="DONE",
            progress_pct=100,
            current_task=f"Responded to {sender}"
            if reply
            else f"No extra output for {sender}",
        )
        if reply:
            self._add_role_thought(
                target, f"Sent solution/guidance back to {sender} ({len(reply)} chars)."
            )
            self.log_and_display_message(
                sender=target,
                recipient=sender,
                performative="INFORM",
                content_preview=f"Peer response to {sender} ({len(reply):,} chars)",
            )
        return reply

    @staticmethod
    def _extract_peer_consult_request(output_text: str) -> tuple[str, str] | None:
        """Detect explicit peer escalation/consultation markers in any agent response."""
        txt = output_text or ""
        m = re.search(
            r"(?:\[\s*CONSULT\s*:\s*([a-zA-Z0-9_\- ]+)\s*\]|ESCALATE_TO\s*:\s*([a-zA-Z0-9_\-]+))\s*([^\n]*)",
            txt,
            re.IGNORECASE,
        )
        if not m:
            return None
        raw_role = (m.group(1) or m.group(2) or "").strip()
        note = (m.group(3) or "Assist with resolving blocking technical issue.").strip()
        resolved = TeamRoleModelRegistry.resolve_role(raw_role)
        if not resolved:
            return None
        return resolved, note

    def get_office_snapshot(self) -> dict[str, Any]:
        """Return a shallow JSON-safe snapshot of current office state and messages."""
        self._sync_control_plane_state()
        st = getattr(self, "_office_state", {})
        roles_copy = {
            k: {
                **v,
                "thoughts": list(v.get("thoughts") or []),
                "artifacts": list(v.get("artifacts") or []),
                "desired_skills": list(v.get("desired_skills") or []),
            }
            for k, v in (st.get("roles") or {}).items()
        }
        return {
            "status": st.get("status", "IDLE"),
            "overall_progress_pct": int(st.get("overall_progress_pct") or 0),
            "active_role": st.get("active_role") or "project_manager",
            "current_handoff": dict(st["current_handoff"])
            if isinstance(st.get("current_handoff"), dict)
            else None,
            "execution_policy": dict(
                st.get("execution_policy") or self._execution_policy
            ),
            "roles": roles_copy,
            "tickets": dict(st.get("tickets") or {})
            if isinstance(st.get("tickets"), dict)
            else {},
            "budget": dict(st.get("budget") or {})
            if isinstance(st.get("budget"), dict)
            else {},
            "org_chart": dict(st.get("org_chart") or {})
            if isinstance(st.get("org_chart"), dict)
            else {},
            "updated_at": time.time(),
        }

    def _emit_office_state(self) -> None:

        cb = getattr(self, "event_callback", None)

        if cb is None:
            return

        try:
            snap = self.get_office_snapshot()

            deliv = self._office_state.get("deliverables")

            if isinstance(deliv, dict) and deliv:
                snap["deliverables"] = dict(deliv)

            snap["messages"] = [
                {
                    "id": m.msg_id,
                    "sender": m.sender_role,
                    "sender_model": m.sender_model,
                    "recipient": m.recipient_role,
                    "performative": m.performative,
                    "content": m.content,
                    "timestamp": m.timestamp,
                }
                for m in self.conversation_log[-40:]
            ]

            cb(snap)

        except Exception as exc:
            logger.debug("Office state callback raised error: %s", exc)

    def _add_role_thought(self, role: str, thought: str) -> None:
        clean = re.sub(r"\s+", " ", str(thought or "")).strip()
        if not clean:
            return
        roles = self._office_state.get("roles") or {}
        if role not in roles:
            return
        thoughts = roles[role].setdefault("thoughts", [])
        if not thoughts or thoughts[-1] != clean[:320]:
            thoughts.append(clean[:320])
            if len(thoughts) > 12:
                del thoughts[:-12]
        self._office_state["updated_at"] = time.time()
        self._emit_office_state()

    def _set_role_state(
        self,
        role: str,
        *,
        status: str | None = None,
        progress_pct: int | None = None,
        current_task: str | None = None,
        overall_pct: int | None = None,
        actual_model: str | None = None,
        cloud_fallback_used: bool | None = None,
        artifact: str | None = None,
    ) -> None:

        roles = self._office_state.get("roles") or {}

        r = roles.get(role)

        if r is not None:
            now = time.time()

            if status is not None:
                r["status"] = status

                if status == "WORKING" and r.get("started_at") is None:
                    r["started_at"] = now

                if status in ("DONE", "ERROR", "SKIPPED"):
                    r["finished_at"] = now

            if progress_pct is not None:
                r["progress_pct"] = max(0, min(100, int(progress_pct)))

            if current_task is not None:
                r["current_task"] = str(current_task)[:180]

            if actual_model is not None and actual_model:
                r["actual_model_used"] = str(actual_model)

            if cloud_fallback_used is not None:
                r["cloud_fallback_used"] = bool(cloud_fallback_used)

            if artifact:
                arts = r.setdefault("artifacts", [])

                if artifact not in arts:
                    arts.append(artifact)

            r["assigned_model"] = self.registry.role_models.get(
                role, r.get("assigned_model", "auto")
            )

        if status == "WORKING":
            self._office_state["active_role"] = role

        if overall_pct is not None:
            self._office_state["overall_progress_pct"] = max(
                int(self._office_state.get("overall_progress_pct") or 0),
                0,
                min(100, int(overall_pct)),
            )

        self._office_state["updated_at"] = time.time()

        self._emit_office_state()

    @staticmethod
    def _is_service_offline_error(text: str) -> bool:
        low = (text or "").lower()
        return any(
            tok in low
            for tok in (
                "is not running",
                "service is not running",
                "connection refused",
                "10061",
                "failed to establish a new connection",
                "pai setup",
                "start ollama",
            )
        )

    @staticmethod
    def _extract_concise_error(text: str) -> str:
        lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
        for ln in reversed(lines):
            if ln.lower().startswith("error:"):
                return ln[6:].strip() or ln
        return lines[-1] if lines else ""

    def get_roster_summary(self) -> str:
        """Returns standard ASCII table of team members and model assignments."""
        lines = [
            "┌──[ HUGUR Autonomous AI Engineering Team (FIPA-ACL Standard) ]────────────────",
            "│ Role                 Title                                Assigned Model",
            "├──────────────────────────────────────────────────────────────────────────────",
        ]
        for role, title in TeamRoleModelRegistry.ROLE_TITLES.items():
            icon = TeamRoleModelRegistry.ROLE_ICONS.get(role, "🤖")
            m = self.registry.role_models.get(role, "unknown")
            fb = self.registry.role_fallbacks.get(role, [])
            fb_str = f" (fallback: {fb[0]})" if fb else ""
            tag = " [custom]" if role in self.registry.custom_roles else " [auto]"
            lines.append(f"│ {icon} {role:<18} {title:<35} {m}{tag}{fb_str}")
        lines.append(
            "└──────────────────────────────────────────────────────────────────────────────"
        )
        return "\n".join(lines)

    def log_and_display_message(
        self,
        sender: str,
        recipient: str,
        performative: str,
        content_preview: str,
        deliverables: dict[str, Any] | None = None,
    ) -> AgentMessage:
        """Logs and renders standard FIPA-ACL inter-agent message in the console."""
        self._msg_counter += 1
        sender_model = self.registry.role_models.get(sender, "local-model")
        msg = AgentMessage(
            msg_id=f"MSG-{self._msg_counter:03d}",
            sender_role=sender,
            sender_model=sender_model,
            recipient_role=recipient,
            performative=performative,
            content=content_preview,
            deliverables=deliverables,
        )
        self.conversation_log.append(msg)

        s_icon = TeamRoleModelRegistry.ROLE_ICONS.get(sender, "🤖")
        r_icon = (
            TeamRoleModelRegistry.ROLE_ICONS.get(recipient, "🤖")
            if recipient != "user"
            else "👤"
        )

        arrow = (
            "──REQUEST──>"
            if performative == "REQUEST"
            else (
                "──INFORM──>"
                if performative == "INFORM"
                else ("──ACCEPT──>" if performative == "ACCEPT" else "──> ")
            )
        )
        self.output_fn(
            f"\n[FIPA-ACL] [{performative}] {s_icon} {sender} ({sender_model}) {arrow} {r_icon} {recipient}"
        )
        self.output_fn(f"   Payload: {content_preview}")
        self._handoff_seq += 1
        self._office_state["current_handoff"] = {
            "from_role": sender,
            "to_role": recipient,
            "performative": performative,
            "label": str(content_preview or "")[:120],
            "seq": self._handoff_seq,
        }
        if recipient in (self._office_state.get("roles") or {}):
            self._office_state["active_role"] = recipient
        self._add_role_thought(
            sender, f"-> {recipient} [{performative}]: {content_preview}"
        )
        return msg

    @staticmethod
    def _extract_thought_summary(raw_text: str) -> tuple[str, str]:
        """Extract <thought>...</thought> reasoning without modifying downstream output."""
        txt = raw_text or ""
        matches = re.findall(r"<thought>([\s\S]*?)</thought>", txt, flags=re.IGNORECASE)
        if not matches:
            return "", txt
        summary = " ".join(m.strip() for m in matches if m.strip())[:320]
        return summary, txt

    def _try_cloud_persona_query(
        self,
        role: str,
        persona_prompt: str,
        target_model: str | None,
        timeout: float,
    ) -> tuple[bool, str, str]:
        """Execute a cloud/zero-key request fail-closed unless internet is enabled."""
        if not _is_internet_allowed_safely():
            return (
                False,
                "Offline Air-Gap Mode active: cloud AI fallback is blocked.",
                "",
            )
        try:
            from research.cloud_ai import query_cloud_ai

            chosen = (target_model or "auto").strip() or "auto"
            ok_c, out_c = query_cloud_ai(
                prompt=persona_prompt,
                model=chosen,
                temperature=0.25,
                max_tokens=3072,
                timeout=min(float(timeout), 120.0),
            )
            if ok_c and str(out_c).strip():
                return True, str(out_c).strip(), chosen
            return False, str(out_c or "Cloud provider returned empty output."), chosen
        except Exception as exc:
            return False, str(exc), ""

    def _build_role_control_context(self, role: str) -> str:
        """Assemble Paperclip charter, attached skills, active ticket, and PARA memory context."""

        blocks: list[str] = []

        roles_map = (
            (self._office_state.get("roles") or {})
            if isinstance(getattr(self, "_office_state", None), dict)
            else {}
        )

        r_meta = roles_map.get(role) or {}

        charter = str(r_meta.get("charter") or "").strip()

        reports_to = r_meta.get("reports_to")

        skills = [
            str(s) for s in (r_meta.get("desired_skills") or []) if str(s).strip()
        ]

        if charter or reports_to:
            blocks.append(
                f"Org Charter (reports_to={reports_to or 'board'}): {charter}"
            )

        if skills:
            blocks.append(f"Attached Desk Skills: {', '.join(skills)}")

        t_id = (getattr(self, "_sprint_tickets_map", None) or {}).get(role) or str(
            r_meta.get("active_ticket") or ""
        )

        if t_id and self._ticket_board is not None:
            tk = self._ticket_board.get_ticket(t_id)

            if tk is not None:
                blocks.append(
                    f"Checked-Out Ticket [{tk.ticket_id}] ({tk.status}): {tk.title}"
                )

        if self.control_plane is not None and self._persist_para_memory:
            try:
                para_ctx = self.control_plane.para.format_context_for_role()

                if para_ctx:
                    blocks.append(para_ctx)

            except (OSError, RuntimeError, ValueError) as exc:
                logger.debug("Failed to format PARA role context: %s", exc)

        return "\n".join(blocks)

    def _record_budget_usage(
        self, role: str, prompt_text: str, output_text: str
    ) -> None:
        """Record call & estimated token consumption against the Paperclip BudgetPolicy."""
        if self._budget_policy is None:
            return
        snap = self._budget_policy.record_usage(
            role,
            prompt_chars=len(prompt_text or ""),
            output_chars=len(output_text or ""),
        )
        self._sync_control_plane_state()
        if snap.get("paused_hold"):
            reason = str(snap.get("hold_reason") or "Budget ceiling reached (100%).")
            self._add_role_thought(
                "project_manager", f"Budget guardrail hold engaged: {reason}"
            )
            self.log_and_display_message(
                sender="project_manager",
                recipient=role,
                performative="INFORM",
                content_preview=f"Budget guardrail auto-pause (100%): {reason}",
            )
        elif (
            snap.get("status") == "warning_80" and snap.get("utilization_pct", 0) >= 80
        ):
            self._add_role_thought(
                "project_manager",
                f"Budget alert at {snap.get('utilization_pct')}% ({snap.get('calls_used')}/{snap.get('calls_limit')} calls).",
            )

    def _checkout_stage_ticket(self, role: str, ticket_key: str) -> None:
        """Atomically check out a sprint ticket for `role` before executing its stage."""
        if self._ticket_board is None:
            return
        t_id = self._sprint_tickets_map.get(ticket_key)
        if not t_id:
            return
        ok, code, msg = self._ticket_board.checkout_ticket(
            t_id,
            agent_role=role,
            run_id=self._sprint_run_id or "sprint",
        )
        if not ok and code == 409:
            self._add_role_thought(
                role, f"Ticket {t_id} checkout conflict (409): {msg}"
            )
        elif ok:
            tk_obj = self._ticket_board.get_ticket(t_id)
            self._add_role_thought(
                role, f"Checked out ticket {t_id}: {tk_obj.title if tk_obj else t_id}"
            )
        self._sync_control_plane_state()
        self._emit_office_state()

    def _complete_stage_ticket(
        self,
        role: str,
        ticket_key: str,
        *,
        status: str = "done",
        comment: str = "",
        artifacts: list[str] | None = None,
    ) -> None:
        """Transition a sprint ticket and wake any downstream blocked tickets."""
        if self._ticket_board is None:
            return
        t_id = self._sprint_tickets_map.get(ticket_key)
        if not t_id:
            return
        ok, woken, msg = self._ticket_board.update_ticket(
            t_id,
            status=status,
            comment=comment,
            author_role=role,
            artifacts=artifacts,
            release_checkout=True,
        )
        if ok and woken:
            self._add_role_thought(
                "project_manager",
                f"Ticket {t_id} -> {status}; unblocked & woke: {', '.join(woken)}.",
            )
        elif not ok and msg:
            self._add_role_thought(role, f"Ticket {t_id} update note: {msg}")
        self._sync_control_plane_state()
        self._emit_office_state()

    def _call_agent_persona(
        self,
        role: str,
        system_role: str,
        instructions: str,
        user_prompt: str,
        timeout: float = 240.0,
    ) -> str:
        """

        Invokes model assigned to the role with memory-safe sequential eviction,

        Paperclip lifecycle/budget guardrails, charter/skill injection,

        direct cloud/zero-key routing, and optional cloud fallback when local execution fails.

        """

        if self._is_cancelled():
            self._last_error = "Sprint cancelled by user."

            return ""

        roles_map = (
            (self._office_state.get("roles") or {})
            if isinstance(getattr(self, "_office_state", None), dict)
            else {}
        )

        if (roles_map.get(role) or {}).get("lifecycle_state") == "paused":
            self._set_role_state(
                role, status="PAUSED", current_task="Paused via Org Control Plane"
            )

            self._add_role_thought(
                role, "Desk paused via Org Control Plane; skipping call."
            )

            return ""

        if self._budget_policy is not None:
            ok_budget, budget_reason = self._budget_policy.can_admit(
                critical=(role == "project_manager")
            )

            if not ok_budget:
                self._last_error = f"Budget guardrail hold: {budget_reason}"

                self._office_state["status"] = "PAUSED"

                self._set_role_state(
                    role, status="PAUSED", current_task=budget_reason[:120]
                )

                self._add_role_thought(
                    role, f"Paused by budget guardrail: {budget_reason}"
                )

                self._emit_office_state()

                return ""

        primary_model = self.registry.role_models.get(role, "qwen2.5-coder:1.5b")

        fallbacks = self.registry.role_fallbacks.get(role, [])

        candidate_queue = [primary_model] + [
            fb for fb in fallbacks if fb != primary_model
        ]

        ctrl_ctx = self._build_role_control_context(role)

        ctrl_block = (
            f"\nPaperclip Org & Memory Context:\n{ctrl_ctx}\n" if ctrl_ctx else ""
        )

        persona_prompt = (
            f"Role: {role}\n"
            f"You are the {system_role} in an autonomous professional software engineering team.\n"
            f"{ctrl_block}"
            f"FIPA-ACL Role Directive:\n{instructions}\n\n"
            f"Team State & Task Context:\n{user_prompt}\n\n"
            f"Respond concisely, strictly adhering to your engineering role."
        )

        from research._shell_pkg.dispatch import CaptureStream, execute_subcommand  # noqa: F401

        exec_fn = self.executor or execute_subcommand

        prev_disable_failover = os.environ.get("PAI_DISABLE_CHAT_FAILOVER")

        os.environ["PAI_DISABLE_CHAT_FAILOVER"] = "1"

        cloud_candidate_attempted = False

        try:
            for attempt_model in candidate_queue:
                if self._is_cancelled():
                    self._last_error = "Sprint cancelled by user."

                    return ""

                # Route explicit Cloud / Zero-Key / Custom Cloud models directly when no test executor is injected

                if self.executor is None and _is_cloud_model_name(attempt_model):
                    cloud_candidate_attempted = True

                    self._add_role_thought(
                        role, f"Routing task to assigned Cloud model '{attempt_model}'."
                    )

                    ok_c, out_c, used_c = self._try_cloud_persona_query(
                        role, persona_prompt, attempt_model, timeout
                    )

                    if ok_c:
                        thought_s, clean_c = self._extract_thought_summary(out_c)

                        if thought_s:
                            self._add_role_thought(role, thought_s)

                        self._set_role_state(role, actual_model=used_c or attempt_model)

                        self._record_budget_usage(role, persona_prompt, clean_c)

                        return clean_c

                    self._last_error = out_c

                    self.output_fn(
                        f"  ⚠️ [Cloud Failover] Role '{role}' on '{attempt_model}' failed ({out_c})."
                    )

                    continue

                # Sequential RAM/VRAM safety: evict previous local Ollama weights before loading a different local model

                if (
                    self.executor is None
                    and self._execution_policy.get("evict_between_roles", True)
                    and not _is_cloud_model_name(attempt_model)
                    and self._last_loaded_local_model
                    and self._last_loaded_local_model.lower() != attempt_model.lower()
                ):
                    try:
                        from research.memory_optimizer import (
                            evict_ollama_loaded_models,
                        )

                        evicted = evict_ollama_loaded_models(
                            except_model=attempt_model, timeout=2.0
                        )

                        if evicted:
                            self._add_role_thought(
                                role,
                                f"Freed RAM/VRAM from {', '.join(evicted)} before running local '{attempt_model}'.",
                            )

                    except (ImportError, OSError, RuntimeError, ValueError) as exc:
                        logger.debug(
                            "Skipping Ollama model eviction before '%s': %s",
                            attempt_model,
                            exc,
                        )

                if self.executor is None and (
                    "ternary-bonsai" in attempt_model.lower()
                    or attempt_model.lower().endswith(".gguf")
                ):
                    self._add_role_thought(
                        role, f"Running local GGUF sidecar '{attempt_model}'..."
                    )

                    try:
                        from research.local_sidecars import SidecarRuntimeManager

                        sc = SidecarRuntimeManager()

                        ok_sc, sc_out = sc.query_llama_cpp(
                            persona_prompt,
                            model_name=attempt_model,
                            timeout=min(timeout, 240.0),
                        )

                        if ok_sc and sc_out and len(sc_out.strip()) > 20:
                            thought_s, clean_sc = self._extract_thought_summary(
                                sc_out.strip()
                            )

                            if thought_s:
                                self._add_role_thought(role, thought_s)

                            self._set_role_state(role, actual_model=attempt_model)

                            self._record_budget_usage(role, persona_prompt, clean_sc)

                            return clean_sc

                        err_text = sc_out or "Ternary Bonsai sidecar unavailable"

                    except Exception as exc:
                        err_text = str(exc)

                    err_note = self._extract_concise_error(err_text)

                    if err_note:
                        self._last_error = err_note

                        self.output_fn(
                            f"  ⚠️ [Sidecar Failover] Role '{role}' on '{attempt_model}' unavailable ({err_note}). Falling back..."
                        )

                    if (
                        len(candidate_queue) > 1
                        and attempt_model != candidate_queue[-1]
                    ):
                        next_model = candidate_queue[
                            candidate_queue.index(attempt_model) + 1
                        ]

                        self.registry.role_models[role] = next_model

                    continue

                exec_argv = [
                    "chat",
                    "--model",
                    attempt_model,
                    "--model-timeout",
                    str(timeout),
                ]

                if "gemma" in attempt_model.lower():
                    exec_argv.append("--gemma4-opt-in")

                exec_argv += ["--", persona_prompt]

                self._add_role_thought(
                    role, f"Running local model '{attempt_model}'..."
                )

                cap_out = io.StringIO()

                cap_err = io.StringIO()

                rc = 0

                err_text = ""

                try:
                    with (
                        contextlib.redirect_stdout(cap_out),
                        contextlib.redirect_stderr(cap_err),
                    ):
                        ret = exec_fn(exec_argv)

                    rc = ret if isinstance(ret, int) else 0

                    out = cap_out.getvalue().strip()

                    err_text = cap_err.getvalue().strip()

                    if rc == 0 and out and len(out) > 20:
                        self._last_loaded_local_model = attempt_model

                        thought_s, clean_out = self._extract_thought_summary(out)

                        if thought_s:
                            self._add_role_thought(role, thought_s)

                        self._set_role_state(role, actual_model=attempt_model)

                        self._record_budget_usage(role, persona_prompt, clean_out)

                        return clean_out

                except Exception as e:
                    rc = 1

                    err_text = f"{cap_err.getvalue().strip()} {e}".strip()

                if self._is_service_offline_error(err_text):
                    self._service_offline = True

                    self._last_error = self._extract_concise_error(err_text) or (
                        "Local AI service (Ollama) is not running on 127.0.0.1:11434. "
                        "Run 'hugur setup' or start Ollama from the Start Menu."
                    )

                    self.output_fn(f"  ❌ [{role}] {self._last_error}")

                    break

                err_note = self._extract_concise_error(err_text)

                if err_note:
                    self._last_error = err_note

                    self.output_fn(
                        f"  ⚠️ [Failover Warning] Role '{role}' on '{attempt_model}' failed ({err_note}). Checking alternatives..."
                    )

                # If failed or returned empty, record failover and try next model

                if len(candidate_queue) > 1 and attempt_model != candidate_queue[-1]:
                    next_model = candidate_queue[
                        candidate_queue.index(attempt_model) + 1
                    ]

                    self.output_fn(
                        f"  🔄 [Auto-Switch] Role '{role}' switching from '{attempt_model}' -> '{next_model}'..."
                    )

                    self.registry.role_models[role] = next_model

            # Cloud Fallback when local execution is constrained / offline / fails,

            # permitted ONLY when offline air-gap is NOT active and either real runtime or explicit allow_cloud_fallback=True.

            cloud_permitted = (
                self.executor is None or self.allow_cloud_fallback is True
            ) and (self.allow_cloud_fallback is not False)

            if (
                cloud_permitted
                and not cloud_candidate_attempted
                and not self._is_cancelled()
            ):
                if not _is_internet_allowed_safely():
                    self._add_role_thought(
                        role,
                        "Offline Air-Gap active: cloud fallback blocked fail-closed.",
                    )

                elif _has_usable_cloud_models():
                    self._add_role_thought(
                        role,
                        "Local model unavailable or memory-constrained; engaging Cloud AI fallback...",
                    )

                    ok_fb, out_fb, used_fb = self._try_cloud_persona_query(
                        role, persona_prompt, "auto", timeout
                    )

                    if ok_fb:
                        self._service_offline = False

                        self._last_error = ""

                        thought_s, clean_fb = self._extract_thought_summary(out_fb)

                        if thought_s:
                            self._add_role_thought(role, thought_s)

                        self._set_role_state(
                            role,
                            status="FALLBACK_CLOUD",
                            actual_model=used_fb or "cloud:auto",
                            cloud_fallback_used=True,
                        )

                        self.log_and_display_message(
                            sender="project_manager",
                            recipient=role,
                            performative="FAILOVER",
                            content_preview=f"Memory/local fallback -> Cloud AI ({used_fb or 'auto'})",
                        )

                        self._record_budget_usage(role, persona_prompt, clean_fb)

                        return clean_fb

                    self._last_error = self._last_error or out_fb

        finally:
            if prev_disable_failover is None:
                os.environ.pop("PAI_DISABLE_CHAT_FAILOVER", None)

            else:
                os.environ["PAI_DISABLE_CHAT_FAILOVER"] = prev_disable_failover

        return ""
