# ruff: noqa: E402
"""Stage 3 of the chat pipeline: streaming emitter, active LLM invocation, and model routing."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from typing import Any

sys.dont_write_bytecode = True

from .chat_jobs import _chat_job_manager
from .lazy import (
    AgentToolLoop,
    ThinkToolsPipeline,
    ThoughtGraph,
    TreeOfThoughtsEngine,
    append_log,
    is_cloud_model,
    is_internet_enabled,
    query_cloud_ai,
    resolve_local_virtual_model,
    score_query_complexity,
)
from .local_inference import (
    _execute_local_with_failover,
    run_local_model_fusion,
)
from .logging_store import _log
from .models_service import (
    is_model_vision_capable,
    set_current_model,
)
from .presets import _mcp_hub


class ChatStreamEmitter:
    """Streams `<think>` and token deltas to `_chat_job_manager` across chunk boundaries."""

    def __init__(
        self,
        task_id: str | None,
        is_aborted: Callable[[], bool],
    ) -> None:
        self.task_id = task_id
        self._is_aborted = is_aborted
        self._in_think = False
        self._buf = ""

    def on_token(self, chunk: str) -> None:
        if not self.task_id or not chunk or self._is_aborted():
            return
        self._buf += chunk
        while self._buf:
            buf = self._buf
            if not self._in_think:
                idx = buf.find("<think>")
                if idx >= 0:
                    if idx > 0:
                        _chat_job_manager.emit_event(
                            self.task_id, "token", {"delta": buf[:idx]}
                        )
                    self._buf = buf[idx + 7 :]
                    self._in_think = True
                    continue
                hold = 0
                for k in range(min(len(buf), 6), 0, -1):
                    if "<think>".startswith(buf[-k:]):
                        hold = k
                        break
                emit_part = buf[: len(buf) - hold] if hold else buf
                if emit_part:
                    _chat_job_manager.emit_event(
                        self.task_id, "token", {"delta": emit_part}
                    )
                self._buf = buf[len(buf) - hold :] if hold else ""
                break
            idx = buf.find("</think>")
            if idx >= 0:
                if idx > 0:
                    _chat_job_manager.emit_event(
                        self.task_id, "think", {"delta": buf[:idx]}
                    )
                self._buf = buf[idx + 8 :]
                self._in_think = False
                continue
            hold = 0
            for k in range(min(len(buf), 7), 0, -1):
                if "</think>".startswith(buf[-k:]):
                    hold = k
                    break
            emit_part = buf[: len(buf) - hold] if hold else buf
            if emit_part:
                _chat_job_manager.emit_event(
                    self.task_id, "think", {"delta": emit_part}
                )
            self._buf = buf[len(buf) - hold :] if hold else ""
            break

    def flush_tail(self) -> None:
        if not self.task_id or not self._buf or self._is_aborted():
            return
        rem = self._buf
        self._buf = ""
        ev_t = "think" if self._in_think else "token"
        _chat_job_manager.emit_event(self.task_id, ev_t, {"delta": rem})

    def reset(self) -> None:
        if self._is_aborted():
            return
        self._in_think = False
        self._buf = ""
        if self.task_id:
            _chat_job_manager.emit_event(self.task_id, "reset", {})


def _local_failover_kwargs(
    req: dict[str, Any],
    asm: dict[str, Any],
    *,
    stream_cb: Callable[[str], None] | None,
    reset_cb: Callable[[], None] | None,
    abort_cb: Callable[[], bool],
    local_metrics: dict[str, Any],
    virtual_route: bool,
    include_response_format: bool = True,
) -> dict[str, Any]:
    inf = asm["inf_params"]
    kw: dict[str, Any] = {
        "temperature": inf["temperature"],
        "top_p": inf["top_p"],
        "max_tokens": inf["max_tokens"],
        "images": req["images_for_ollama"],
        "num_ctx": asm["ctx_size"],
        "on_token": stream_cb,
        "on_reset": reset_cb,
        "abort_fn": abort_cb,
        "virtual_route": virtual_route,
        "metrics_out": local_metrics,
        "repeat_penalty": inf["repeat_penalty"],
        "min_p": inf["min_p"],
        "top_k": inf["top_k"],
        "seed": inf["seed"],
        "stop": inf["stop"],
        "reasoning_effort": inf["reasoning_effort"],
    }
    if include_response_format:
        kw["response_format"] = inf["response_format"]
    return kw


def make_active_llm_invoker(
    req: dict[str, Any],
    asm: dict[str, Any],
    *,
    stream_cb: Callable[[str], None] | None,
    reset_cb: Callable[[], None] | None,
    abort_cb: Callable[[], bool],
    local_metrics: dict[str, Any],
) -> Callable[..., tuple[bool, str]]:
    """Build the `_invoke_active_llm(sys_p, usr_p, allow_stream=False)` callback."""
    inf = asm["inf_params"]

    def _invoke_active_llm(
        sys_p: str, usr_p: str, allow_stream: bool = False
    ) -> tuple[bool, str]:
        if abort_cb():
            return False, "Generation cancelled by user"
        combined_p = f"{sys_p}\n\n{usr_p}"
        cb = stream_cb if allow_stream else None
        rcb = reset_cb if allow_stream else None
        if asm["is_direct_local"]:
            ok_d, rep_d, _used_d = _execute_local_with_failover(
                asm["installed_map"][asm["req_model_lower"]],
                asm["installed_names"],
                combined_p,
                **_local_failover_kwargs(
                    req,
                    asm,
                    stream_cb=cb,
                    reset_cb=rcb,
                    abort_cb=abort_cb,
                    local_metrics=local_metrics,
                    virtual_route=False,
                    include_response_format=False,
                ),
            )
            return ok_d, rep_d
        if asm["can_use_cloud"] and (is_cloud_model(asm["model"]) or asm["is_virtual"]):
            images_for_ollama = req["images_for_ollama"]
            ok_c, rep_c = query_cloud_ai(
                prompt=combined_p,
                model=asm["model"],
                temperature=inf["temperature"],
                top_p=inf["top_p"],
                max_tokens=asm["cloud_max_tokens"],
                images=images_for_ollama or None,
                on_token=cb,
                on_reset=rcb,
                abort_fn=abort_cb,
                reasoning_effort=inf["reasoning_effort"],
            )
            if ok_c and str(rep_c).strip():
                return True, rep_c
            if abort_cb():
                return False, "Generation cancelled by user"
        if asm["installed_names"]:
            tgt = asm["installed_map"].get(
                asm["req_model_lower"]
            ) or resolve_local_virtual_model(asm["model"], asm["installed_names"])
            ok_v, rep_v, _used_v = _execute_local_with_failover(
                tgt,
                asm["installed_names"],
                combined_p,
                **_local_failover_kwargs(
                    req,
                    asm,
                    stream_cb=cb,
                    reset_cb=rcb,
                    abort_cb=abort_cb,
                    local_metrics=local_metrics,
                    virtual_route=True,
                    include_response_format=False,
                ),
            )
            return ok_v, rep_v
        return False, ""

    return _invoke_active_llm


def _exec_deep_think(
    req: dict[str, Any],
    mem_ctx: dict[str, Any],
    ground_ctx: dict[str, Any],
    asm: dict[str, Any],
    invoke_llm: Callable[..., tuple[bool, str]],
) -> tuple[str, str, str, str]:
    """Run Tree-of-Thoughts + ThinkTools deep reasoning pipeline."""
    model = asm["model"]
    installed_names = asm["installed_names"]
    installed_map = asm["installed_map"]
    req_model_lower = asm["req_model_lower"]
    actual_model_used = asm["actual_model_used"]

    if (
        not asm["is_direct_local"]
        and asm["can_use_cloud"]
        and (is_cloud_model(model) or asm["is_virtual"])
    ):
        actual_model_used = f"{model} [Deep Think]"
    elif installed_names:
        tgt = installed_map.get(req_model_lower) or resolve_local_virtual_model(
            model, installed_names
        )
        actual_model_used = f"{tgt} [Deep Think]"

    deep_goal = req["mention_clean_query"] or req["raw_prompt"]
    history = mem_ctx["history"]
    complexity_eval = score_query_complexity(
        deep_goal,
        history_len=len(history) if isinstance(history, list) else 0,
        summoned_count=len(req["mention_res"].matched_agents),
        has_project=bool(req["project_path"]),
    )
    deep_context = "\n\n".join(
        x
        for x in [
            asm["coref_guidance"].strip(),
            asm["att_prefix"].strip(),
            asm["rag_prefix"].strip(),
            asm["proj_context"][:2200].strip(),
            ground_ctx["grounding_context"][:1500].strip(),
            mem_ctx["contextual_prompt"][:1200].strip()
            if (history and not asm["proj_context"])
            else "",
        ]
        if x
    )
    deep_persona = "\n\n".join(
        x
        for x in [
            req["mention_res"].persona_context.strip(),
            asm["skills_ctx"][:1000].strip()
            if (
                asm["skills_ctx"]
                and req["mention_res"].persona_context not in asm["skills_ctx"]
            )
            else "",
            asm["voice_ctx"][:400].strip(),
        ]
        if x
    )
    deep_graph = ThoughtGraph(goal=deep_goal)
    tot_engine = TreeOfThoughtsEngine(
        llm_fn=invoke_llm,
        graph=deep_graph,
        breadth=complexity_eval.tot_breadth,
        max_depth=complexity_eval.tot_depth,
        beam_width=2 if complexity_eval.level == "high" else 1,
    )
    tot_res = tot_engine.solve(
        deep_goal,
        context=deep_context,
        strategy=req["tot_strategy"],
        persona_context=deep_persona,
    )
    fast_stages = (
        [
            s
            for s in ThinkToolsPipeline.DEFAULT_STAGES
            if s[0] in ("BedRock", "LaserLogic", "ProofGuard")
        ]
        if complexity_eval.thinktools_mode == "fast"
        else None
    )
    tt_res = ThinkToolsPipeline(llm_fn=invoke_llm, graph=deep_graph).run(
        deep_goal,
        context="\n\n".join(
            x for x in [deep_context[:1200], tot_res.best_answer[:2200]] if x
        ),
        stages=fast_stages,
        persona_context=deep_persona,
        graph_bridge=mem_ctx["active_graph_bridge"] if asm["attach_ws"] else None,
    )
    deep_graph_mermaid = deep_graph.to_mermaid()
    summoned_hdr = (
        "Active @Agents: "
        + ", ".join(
            f"@{a.get('short_alias') or a.get('id')}"
            for a in req["mention_res"].matched_agents
        )
        + "\n"
        if req["mention_res"].matched_agents
        else ""
    )
    think_text = (
        f"Strategy: Adaptive Tree-of-Thoughts ({req['tot_strategy'].upper()}, complexity={complexity_eval.level}) + ThinkTools ({complexity_eval.thinktools_mode})\n"
        f"{summoned_hdr}"
        f"Context Mode: {asm['context_mode_eval'].mode} | Window: {asm['ctx_size']} tokens ({asm['ctx_budget'].tier})\n"
        f"Explored Nodes: {tot_res.explored_nodes} (Pruned: {tot_res.pruned_nodes})\n"
        f"Confidence: {tt_res.confidence:.2f} | Verdict: {tt_res.verdict}\n\n"
        f"{tot_res.best_answer[:1800]}"
    )
    reply_text = tt_res.final_synthesis or tot_res.best_answer
    return reply_text, think_text, deep_graph_mermaid, actual_model_used


def _exec_virtual_route(
    req: dict[str, Any],
    asm: dict[str, Any],
    *,
    stream_cb: Callable[[str], None] | None,
    reset_cb: Callable[[], None] | None,
    abort_cb: Callable[[], bool],
    local_metrics: dict[str, Any],
) -> tuple[str, str, str, bool]:
    """Execute virtual routing ('auto', 'auto:fast', 'auto:smart', 'fusion').

    Returns ``(reply_text, error_msg, actual_model_used, aborted)``.
    """
    model = asm["model"]
    req_model_lower = asm["req_model_lower"]
    installed_names = asm["installed_names"]
    actual_model_used = asm["actual_model_used"]
    prompt = asm["prompt"]
    inf = asm["inf_params"]
    images_for_ollama = req["images_for_ollama"]
    reply_text = ""
    error_msg = ""
    used_cloud = False

    if is_internet_enabled() and asm["has_keys"]:
        ok_cloud, res_cloud = query_cloud_ai(
            prompt=prompt,
            model=model,
            temperature=inf["temperature"],
            top_p=inf["top_p"],
            max_tokens=asm["cloud_max_tokens"],
            images=images_for_ollama or None,
            on_token=stream_cb,
            on_reset=reset_cb,
            abort_fn=abort_cb,
            response_format=inf["response_format"],
            reasoning_effort=inf["reasoning_effort"],
        )
        if ok_cloud:
            return res_cloud, "", actual_model_used, False
        if abort_cb():
            return "", "Generation cancelled by user", actual_model_used, True
        if reset_cb:
            reset_cb()
        append_log(
            f"[Hybrid Route] Cloud virtual route for '{model}' throttled/failed ({res_cloud}). Seamlessly engaging local model engine."
        )

    if not used_cloud and not reply_text:
        if installed_names:
            if (
                req_model_lower == "fusion"
                and len(installed_names) >= 2
                and not req["images_for_ollama"]
            ):
                fast_m = resolve_local_virtual_model("auto:fast", installed_names)
                smart_m = resolve_local_virtual_model("auto:smart", installed_names)
                actual_model_used = f"fusion({fast_m}+{smart_m})"
                ok_f, res_f = run_local_model_fusion(
                    fast_m,
                    smart_m,
                    prompt,
                    temperature=inf["temperature"],
                    num_ctx=asm["ctx_size"],
                    top_p=inf["top_p"],
                    max_tokens=inf["max_tokens"],
                    reasoning_effort=inf["reasoning_effort"],
                )
                return (
                    (res_f if ok_f else ""),
                    ("" if ok_f else res_f),
                    actual_model_used,
                    False,
                )

            local_target = resolve_local_virtual_model(model, installed_names)
            if req["images_for_ollama"] and not is_model_vision_capable(
                local_target, allow_ollama_probe=False
            ):
                vision_local = next(
                    (
                        n
                        for n in installed_names
                        if is_model_vision_capable(n, allow_ollama_probe=False)
                    ),
                    None,
                )
                if vision_local:
                    local_target = vision_local
            ok_l, res_l, actual_model_used = _execute_local_with_failover(
                local_target,
                installed_names,
                prompt,
                **_local_failover_kwargs(
                    req,
                    asm,
                    stream_cb=stream_cb,
                    reset_cb=reset_cb,
                    abort_cb=abort_cb,
                    local_metrics=local_metrics,
                    virtual_route=True,
                ),
            )
            return (
                (res_l if ok_l else ""),
                ("" if ok_l else res_l),
                actual_model_used,
                False,
            )

        if not is_internet_enabled():
            error_msg = (
                "Internet access is disabled (Offline Mode active) and no local models are installed.\n\n"
                "Tip: Please install a local model like 'llama3.2:1b' from the Local Models tab or enable Internet."
            )
        else:
            ok_cloud, res_cloud = query_cloud_ai(
                prompt=prompt,
                model=model,
                temperature=inf["temperature"],
                top_p=inf["top_p"],
                max_tokens=asm["cloud_max_tokens"],
                images=images_for_ollama or None,
                on_token=stream_cb,
                on_reset=reset_cb,
                abort_fn=abort_cb,
                response_format=inf["response_format"],
                reasoning_effort=inf["reasoning_effort"],
            )
            if ok_cloud:
                reply_text = res_cloud
            elif abort_cb():
                return "", "Generation cancelled by user", actual_model_used, True
            else:
                error_msg = (
                    f"{res_cloud}\n\nTip: You can add a free API key (Gemini, Groq, Cerebras) in the Cloud AI tab, "
                    "or install a fast local model like 'llama3.2:1b' from the Local Models tab."
                )

    return reply_text, error_msg, actual_model_used, False


def _exec_explicit_cloud(
    req: dict[str, Any],
    asm: dict[str, Any],
    *,
    stream_cb: Callable[[str], None] | None,
    reset_cb: Callable[[], None] | None,
    abort_cb: Callable[[], bool],
    local_metrics: dict[str, Any],
) -> tuple[str, str, str, bool]:
    """Execute explicit cloud model with offline/failure local fallback."""
    model = asm["model"]
    installed_names = asm["installed_names"]
    actual_model_used = asm["actual_model_used"]
    prompt = asm["prompt"]
    inf = asm["inf_params"]

    if not is_internet_enabled():
        append_log(
            f"[Cloud Route] Internet is disabled. Cloud model '{model}' blocked."
        )
        if installed_names:
            local_target = resolve_local_virtual_model(model, installed_names)
            append_log(
                f"[Offline Fallback] Seamlessly engaging local model '{local_target}' because internet is disabled."
            )
            ok_l, res_l, used_fb = _execute_local_with_failover(
                local_target,
                installed_names,
                prompt,
                **_local_failover_kwargs(
                    req,
                    asm,
                    stream_cb=stream_cb,
                    reset_cb=reset_cb,
                    abort_cb=abort_cb,
                    local_metrics=local_metrics,
                    virtual_route=True,
                ),
            )
            actual_model_used = f"{used_fb} (offline fallback)"
            return (
                (res_l if ok_l else ""),
                (
                    ""
                    if ok_l
                    else f"Internet is disabled and local fallback '{used_fb}' failed: {res_l}"
                ),
                actual_model_used,
                False,
            )
        return (
            "",
            (
                f"Internet access is disabled (Offline Mode active). Cloud model '{model}' cannot be reached.\n\n"
                "Tip: Install a local model from the Local Models tab or re-enable Internet."
            ),
            actual_model_used,
            False,
        )

    images_for_ollama = req["images_for_ollama"]
    ok_cloud, res_cloud = query_cloud_ai(
        prompt=prompt,
        model=model,
        temperature=inf["temperature"],
        top_p=inf["top_p"],
        max_tokens=asm["cloud_max_tokens"],
        images=images_for_ollama or None,
        on_token=stream_cb,
        on_reset=reset_cb,
        abort_fn=abort_cb,
        response_format=inf["response_format"],
        reasoning_effort=inf["reasoning_effort"],
    )
    if ok_cloud:
        return res_cloud, "", actual_model_used, False
    if abort_cb():
        return "", "Generation cancelled by user", actual_model_used, True

    if reset_cb:
        reset_cb()
    append_log(
        f"[Cloud Route] Cloud model '{model}' failed ({res_cloud}). Checking local fallback."
    )
    if installed_names:
        local_target = resolve_local_virtual_model(model, installed_names)
        append_log(
            f"[Fallback Route] Seamlessly engaging local model '{local_target}' after cloud model failure."
        )
        ok_l, res_l, used_fb = _execute_local_with_failover(
            local_target,
            installed_names,
            prompt,
            **_local_failover_kwargs(
                req,
                asm,
                stream_cb=stream_cb,
                reset_cb=reset_cb,
                abort_cb=abort_cb,
                local_metrics=local_metrics,
                virtual_route=True,
            ),
        )
        actual_model_used = f"{used_fb} (local fallback)"
        return (
            (res_l if ok_l else ""),
            (
                ""
                if ok_l
                else f"{res_cloud}\n\nLocal model fallback also failed: {res_l}"
            ),
            actual_model_used,
            False,
        )
    return "", res_cloud, actual_model_used, False


def execute_model_routing(
    req: dict[str, Any],
    mem_ctx: dict[str, Any],
    ground_ctx: dict[str, Any],
    asm: dict[str, Any],
    *,
    task_id: str | None,
    is_job_aborted: Callable[[], bool],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Execute model inference (Deep Think, Multi-Agent Panel, MCP Loop, or Direct/Virtual/Cloud/Local).

    Returns ``(exec_result, early_error_or_abort_response)``.
    """
    emitter = ChatStreamEmitter(task_id=task_id, is_aborted=is_job_aborted)
    stream_cb = emitter.on_token if task_id else None
    reset_cb = emitter.reset if task_id else None
    turn_t0 = time.monotonic()
    local_metrics: dict[str, Any] = {}
    invoke_llm = make_active_llm_invoker(
        req,
        asm,
        stream_cb=stream_cb,
        reset_cb=reset_cb,
        abort_cb=is_job_aborted,
        local_metrics=local_metrics,
    )

    reply_text = ""
    think_text = ""
    error_msg = ""
    deep_graph_mermaid = ""
    tool_trace: list[dict[str, Any]] = []
    pending_mcp_hitl = None
    actual_model_used: str = asm["actual_model_used"]

    model = asm["model"]
    installed_names = asm["installed_names"]
    installed_map = asm["installed_map"]
    req_model_lower = asm["req_model_lower"]
    preset_mcp_allowlist = req["preset_mcp_allowlist"]
    live_mcp_clients = (
        {
            k: v
            for k, v in _mcp_hub.get_live_clients().items()
            if k in preset_mcp_allowlist
        }
        if preset_mcp_allowlist is not None
        else _mcp_hub.get_live_clients()
    )

    is_deep_think = req["is_deep_think"]
    raw_prompt = req["raw_prompt"]
    if is_deep_think and raw_prompt:
        reply_text, think_text, deep_graph_mermaid, actual_model_used = (
            _exec_deep_think(req, mem_ctx, ground_ctx, asm, invoke_llm)
        )
    elif len(req["mention_res"].matched_agents) >= 2 and (
        asm["is_direct_local"] or installed_names or asm["can_use_cloud"]
    ):
        try:
            try:
                from research.multi_agent import MultiAgentTeam
            except ImportError:
                from multi_agent import MultiAgentTeam  # type: ignore[import-not-found,no-redef]
            panel_team = MultiAgentTeam(model_name=model)
            panel_res = panel_team.run_summoned_agent_panel(
                task_prompt=req["mention_clean_query"],
                summoned_agents=req["mention_res"].matched_agents,
                context_prompt="\n\n".join(
                    x
                    for x in [
                        asm["att_prefix"].strip(),
                        asm["rag_prefix"].strip(),
                        ground_ctx["grounding_context"][:1400],
                        asm["proj_context"][:1800],
                        mem_ctx["contextual_prompt"][:1400],
                    ]
                    if x
                ),
                learned_skills_context=asm["skills_ctx"][:1400],
            )
            if panel_res.get("success") and panel_res.get("response"):
                reply_text = panel_res["response"]
                think_text = panel_res.get("thinking", "")
                actual_model_used = f"{model} [Multi-Agent Panel: {len(req['mention_res'].matched_agents)} roles]"
        except Exception:
            _log.debug(
                "execute_model_routing: panel suppressed exception", exc_info=True
            )
        if not reply_text:
            loop_fb_ok, loop_fb_txt = invoke_llm(
                asm["cognitive_system_prompt"], asm["prompt"]
            )
            if loop_fb_ok:
                reply_text = loop_fb_txt
            else:
                error_msg = "Failed to execute multi-agent panel."
    elif live_mcp_clients and (
        asm["is_direct_local"] or installed_names or asm["can_use_cloud"]
    ):
        loop_turns = (
            8
            if asm["ctx_budget"].tier == "HIGH"
            else (5 if asm["ctx_budget"].tier == "BALANCED" else 3)
        )
        loop = AgentToolLoop(
            hub=_mcp_hub,
            llm_fn=invoke_llm,
            max_turns=loop_turns,
            allowed_servers=preset_mcp_allowlist,
        )
        loop_sys = (
            f"{asm['cognitive_system_prompt']}\n\n{asm['openui_guidance']}".strip()
            if asm["openui_guidance"]
            else asm["cognitive_system_prompt"]
        )
        loop_res = loop.run(
            system_prompt=loop_sys,
            user_prompt=asm["prompt"].split("User Query:\n", 1)[-1]
            if "User Query:\n" in asm["prompt"]
            else asm["llm_user_query"],
            initial_tainted=bool(
                ground_ctx["grounding_context"] or asm["enveloped_ctx"]
            ),
            confirm_fn=None,
        )
        reply_text = loop_res.final_reply
        tool_trace = loop_res.tool_trace
        pending_mcp_hitl = loop_res.pending_hitl
        if (
            installed_names
            and not (
                asm["can_use_cloud"] and (is_cloud_model(model) or asm["is_virtual"])
            )
            and not asm["is_direct_local"]
        ):
            actual_model_used = resolve_local_virtual_model(model, installed_names)
    elif asm["is_direct_local"]:
        ok_l, res_l, actual_model_used = _execute_local_with_failover(
            installed_map[req_model_lower],
            installed_names,
            asm["prompt"],
            **_local_failover_kwargs(
                req,
                asm,
                stream_cb=stream_cb,
                reset_cb=reset_cb,
                abort_cb=is_job_aborted,
                local_metrics=local_metrics,
                virtual_route=False,
            ),
        )
        if ok_l:
            reply_text = res_l
        else:
            error_msg = res_l
    elif asm["is_virtual"]:
        reply_text, error_msg, actual_model_used, aborted = _exec_virtual_route(
            req,
            asm,
            stream_cb=stream_cb,
            reset_cb=reset_cb,
            abort_cb=is_job_aborted,
            local_metrics=local_metrics,
        )
        if aborted:
            return None, {
                "success": False,
                "aborted": True,
                "error": "Generation cancelled by user",
            }
    elif is_cloud_model(model):
        reply_text, error_msg, actual_model_used, aborted = _exec_explicit_cloud(
            req,
            asm,
            stream_cb=stream_cb,
            reset_cb=reset_cb,
            abort_cb=is_job_aborted,
            local_metrics=local_metrics,
        )
        if aborted:
            return None, {
                "success": False,
                "aborted": True,
                "error": "Generation cancelled by user",
            }
    else:
        if installed_names and model not in installed_names:
            model = resolve_local_virtual_model("auto", installed_names)
            set_current_model(model)
        ok_l, res_l, actual_model_used = _execute_local_with_failover(
            model,
            installed_names,
            asm["prompt"],
            **_local_failover_kwargs(
                req,
                asm,
                stream_cb=stream_cb,
                reset_cb=reset_cb,
                abort_cb=is_job_aborted,
                local_metrics=local_metrics,
                virtual_route=False,
            ),
        )
        if ok_l:
            reply_text = res_l
        else:
            error_msg = res_l

    emitter.flush_tail()

    if is_job_aborted():
        return None, {
            "success": False,
            "aborted": True,
            "error": "Generation cancelled by user",
        }
    if error_msg and not reply_text:
        return None, {"success": False, "error": error_msg}

    return {
        "reply_text": reply_text,
        "think_text": think_text,
        "error_msg": error_msg,
        "deep_graph_mermaid": deep_graph_mermaid,
        "tool_trace": tool_trace,
        "pending_mcp_hitl": pending_mcp_hitl,
        "actual_model_used": actual_model_used,
        "turn_t0": turn_t0,
        "local_metrics": local_metrics,
        "invoke_llm": invoke_llm,
    }, None
