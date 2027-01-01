"""Conversational chat, memory, voice, cowork, council, setup, and cloud CLI subcommands."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from pathlib import Path

from research._pai_pkg.runtime import (
    _emit_generator_error,
    _resolve_route_or_exit,
    call_model_generate,
)
from research._shell_pkg import terminal as _shell_terminal
from research._shell_pkg.terminal import (
    CYAN as CYAN,
)
from research._shell_pkg.terminal import (
    YELLOW as YELLOW,
)
from research._shell_pkg.terminal import (
    colorize as colorize,
)
from research._shell_pkg.terminal import (
    get_current_system_clock_context as get_current_system_clock_context,
)
from research._shell_pkg.terminal import (
    should_enable_color as should_enable_color,
)

_diagnostic_log = logging.getLogger(__name__)

# Finding ES (Layer 3): Deterministic time-sensitive notice and keyword heuristic
TIME_SENSITIVE_NOTICE = (
    "HUGUR is offline. This answer comes from the model's training data and may be outdated. "
    "It was not checked against the internet."
)

# Finding FC: Keywords indicating model/sampling parameter or code context (skips temperature heuristic)
LLM_PARAM_KEYWORDS = re.compile(
    r"\b(model|llm|parameter|sampling|top_p|top-k|top_k|code)\b",
    re.IGNORECASE,
)

# Finding FC: Temperature patterns evaluated only when prompt does not mention model parameters or code
TEMPERATURE_PATTERNS = (
    r"\btemperature\s+(today|now|tonight|tomorrow|outside)\b",
    r"\btemperature\s+in\s+(?!(the|a|an|this|that|my|your)\b)\w+\b",
    r"\b(current|today('s)?|tomorrow('s)?|outside)\s+temperature\b",
)

TIME_SENSITIVE_PATTERNS = (
    # English word-boundary patterns (Finding EV)
    r"\bpresident\b",
    r"\bprime\s+minister\b",
    r"\bcurrent\s+leader\b",
    r"\bcurrent\s+government\b",
    r"\bwho\s+is\s+the\s+president\b",
    r"\bwho\s+won\b",
    r"\bprice\s+of\s+(bitcoin|crypto|gold|stock|oil|petrol|diesel|egg|rice)\b",
    r"\b(stock|share|crypto|bitcoin|gold|oil)\s+price\b",
    r"\b(exchange|dollar|inflation)\s+rate\b",
    # Live weather patterns (Finding FA & Finding FC: live-sense only, not bare flags/parameters)
    r"\bweather\s+forecast\b",
    r"\bweather\s+(today|now|tonight|tomorrow)\b",
    r"\bweather\s+in\s+(?!(the|a|an|this|that|my|your)\b)\w+\b",
    r"\b(today('s)?|tomorrow('s)?|current)\s+weather\b",
    r"\bis\s+it\s+raining\b",
    r"\b(latest|newest)\s+(\w+\s+)?(version|news|release|update|model)\b",
    r"\b(breaking\s+news|current\s+events|headlines)\b",
    r"\b(election\s+result|election\s+winner)\b",
    r"\bmatch\s+score\b",
    # Singlish
    r"\bpresident\s+kawda\b",
    r"\bjanadhipathi\s+kawda\b",
    r"\bagamathi\s+kawda\b",
    r"\bdan\s+president\b",
    r"\bdan\s+agamathi\b",
    r"\b(badu|gas|thel|dollar)\s+mila\b",
    r"\bmila\s+kiyada\b",
    r"\bdollar\s+(rate|eka)\b",
    r"\bkalagunaya\b",
    r"\bwessa(da|\s+dan)?\b",
    r"\baluth(ma)?\s+(\w+\s+)?(news|model|version)\b",
    r"\bchande\b",
    # Sinhala Unicode
    r"ජනාධිපති\s+කවුද",
    r"අගමැති\s+කවුද",
    r"වත්මන්\s+ජනාධිපති",
    r"වර්තමාන\s+ජනාධිපති",
    r"කාලගුණය",
    r"වැස්ස",
    r"ප්‍රවෘත්ති",
    r"අලුත්(ම)?\s+තොරතුරු",
    r"මිල\s+කීයද",
    r"ඩොලර්\s+රේට්",
    r"මැතිවරණ",
)


def is_time_sensitive_prompt(prompt: str) -> bool:
    """
    Deterministic heuristic for time-sensitive prompts (Finding ES Layer 3, Finding FA, Finding FC).
    Matches word-boundary regex patterns in English, Singlish, and Sinhala.
    Honest limitation: This keyword heuristic can miss novel temporal questions
    and may occasionally flag non-temporal inquiries that contain these keywords.
    """
    if not prompt:
        return False
    clean = str(prompt).strip()
    if any(re.search(pat, clean, re.IGNORECASE) for pat in TIME_SENSITIVE_PATTERNS):
        return True
    if not LLM_PARAM_KEYWORDS.search(clean):
        if any(re.search(pat, clean, re.IGNORECASE) for pat in TEMPERATURE_PATTERNS):
            return True
    return False


# Finding ES (Layer 0) & Finding EZ: Closed list of templates for plain date/time/day queries.
# Layer 0 recognises only short complete questions (<= 8 words) matched against this closed set.
FILLER_PREFIX_PATTERNS = (
    r"^(please|pls|hey|hi|hello|sir)\b\s*",
    r"^(can|could|will|would)\s+you\s+(please\s+)?(tell|give)\s+(me\s+)?\b\s*",
    r"^(can|could|will|would)\s+you\s+(please\s+)?\b\s*",
    r"^(tell|give)\s+me\s+\b\s*",
    r"^(karunakara|aneka)\s+\b\s*",
)
FILLER_SUFFIX_PATTERNS = (r"\s*\b(please|pls|sir|kiyanna|balanna)\s*$",)

PLAIN_DATETIME_TEMPLATES = (
    # English templates (full sentence matches)
    r"what is (the )?(current )?date",
    r"what is (the )?(current )?time",
    r"what time is it",
    r"what day is (it )?today",
    r"what is (the )?day today",
    r"what is today date",
    r"(the )?(current )?date and time",
    r"(the )?(current )?time and date",
    r"(the )?(current )?date",
    r"(the )?(current )?time",
    r"today date",
    r"(the )?current day",
    # Singlish
    r"(ada|adha) dawasa( monawada)?",
    r"(ada|adha) dinaya( monawada)?",
    r"welawa kiyada",
    r"welawa monawada",
    r"dan welawa( kiyada)?",
    r"dan time eka( kiyada)?",
    r"time eka kiyada",
    # Sinhala Unicode
    r"අද දිනය( කුමක්ද)?",
    r"අද දවස( කුමක්ද)?",
    r"වෙලාව කීයද",
    r"වේලාව කීයද",
    r"දිනය කුමක්ද",
    r"දැන් වෙලාව( කීයද)?",
    r"දැන් වේලාව( කීයද)?",
)


def is_plain_datetime_query(prompt: str) -> bool:
    """
    Deterministic recogniser for plain date/time/day questions (Finding ES Layer 0 & Finding EZ).
    Recognises only short, complete questions (limit of 8 words) that fully match
    a closed list of templates in English, Singlish, and Sinhala.
    Anything else (tasks, time zones, places, formats, extra words) is rejected
    and routed to the model path, which already carries the clock in the prompt.
    """
    if not prompt:
        return False
    words = str(prompt).strip().split()
    if len(words) > 8:
        return False

    clean = str(prompt).strip().lower()
    clean = clean.replace("what's", "what is").replace("whats", "what is")
    clean = clean.replace("today's", "today").replace("todays", "today")
    clean = re.sub(r"[?!.,:;\"'()_\-]", " ", clean)
    clean = " ".join(clean.split())

    stripped = True
    while stripped:
        stripped = False
        for pat in FILLER_PREFIX_PATTERNS:
            new_clean = re.sub(pat, "", clean, flags=re.IGNORECASE)
            if new_clean != clean:
                clean = new_clean.strip()
                stripped = True
        for pat in FILLER_SUFFIX_PATTERNS:
            new_clean = re.sub(pat, "", clean, flags=re.IGNORECASE)
            if new_clean != clean:
                clean = new_clean.strip()
                stripped = True

    return any(
        re.fullmatch(pat, clean, re.IGNORECASE) for pat in PLAIN_DATETIME_TEMPLATES
    )


def is_plain_wifi_query(prompt: str) -> bool:
    """Checks if a user chat prompt is inquiring about local Wi-Fi networks."""
    p = str(prompt).lower()
    wifi_terms = [
        "wifi",
        "wi-fi",
        "wlan",
        "hotspot",
        "wireless",
        "network",
        "වයිෆයි",
        "නෙට්වර්ක්",
    ]
    scan_terms = [
        "scan",
        "show",
        "list",
        "search",
        "available",
        "detect",
        "see",
        "around",
        "check",
        "signal",
        "strength",
        "what",
        "which",
        "monawada",
        "thiyenne",
        "thiyena",
        "penwanna",
        "balanna",
        "kiyanna",
        "ganna",
        "පෙන්වන්න",
        "බලන්න",
        "තියෙන්නෙ",
        "තියෙන",
        "මොනවද",
        "මොනවාද",
        "අසල",
        "හොයන්න",
    ]
    has_wifi = any(t in p for t in wifi_terms)
    has_scan = any(s in p for s in scan_terms) or len(p.split()) <= 3
    return has_wifi and has_scan


def cmd_chat(args) -> int:
    """Executes general and bilingual (Singlish/Sinhala/English) assistant chat (M7)."""
    from research.ingest import sanitize_terminal_output
    from research.router import ModelRouter, detect_singlish_or_sinhala

    user_prompt = getattr(args, "prompt", "")
    if not user_prompt or not str(user_prompt).strip():
        print("Error: Chat prompt cannot be empty.", file=sys.stderr)
        return 1

    # Finding ES (Layer 0): Plain date/time questions answered directly from clock without model invocation
    if is_plain_datetime_query(user_prompt):
        d, t, tz = _shell_terminal.get_current_system_clock_context()
        clock_response = f"Current local time: {d} {t} {tz}"
        if getattr(args, "json", False):
            print(
                json.dumps(
                    {
                        "success": True,
                        "source": "system_clock",
                        "prompt": user_prompt,
                        "response": clock_response,
                    },
                    indent=2,
                )
            )
        else:
            print(clock_response)
        return 0

    time_sensitive = is_time_sensitive_prompt(user_prompt)

    gemma_opt = getattr(args, "gemma4_opt_in", False)
    singlish_detected = detect_singlish_or_sinhala(user_prompt)

    model_name, route_reason_codes, route_explanation, route_err = (
        _resolve_route_or_exit(
            args,
            "chat",
            prompt_text=user_prompt,
            gemma4_opt_in=gemma_opt,
        )
    )
    if route_err is not None:
        return route_err
    assert model_name is not None

    # Finding ES (Layers 1 & 2): Local clock context and offline boundaries
    import datetime

    now = datetime.datetime.now().astimezone()
    clock_ctx = f"{now.strftime('%Y-%m-%d (%A)')}, {now.strftime('%H:%M:%S')} {now.strftime('%Z (UTC%z)')}"

    wifi_context = ""
    if is_plain_wifi_query(user_prompt):
        try:
            from research import pc_diagnostics

            ifaces = pc_diagnostics.get_connected_wifi_interfaces()
            detected_nets = pc_diagnostics.scan_nearby_wifi_networks()
            ctx_parts = []
            for iface in ifaces:
                if str(iface.get("state") or "").lower() == "connected":
                    ctx_parts.append(
                        f"- CONNECTED Wi-Fi: SSID='{iface.get('ssid', 'Unknown')}', Signal={iface.get('signal', '?')}, Band={iface.get('band', '?')}, Channel={iface.get('channel', '?')}, Rx/Tx={iface.get('rx_mbps', '?')}/{iface.get('tx_mbps', '?')} Mbps, Security={iface.get('authentication', '?')}"
                    )
            for n in detected_nets:
                s_name = n.get("ssid", "Unknown")
                s_sig = n.get("signal_display") or (
                    n["signals"][0] if n.get("signals") else "Unknown"
                )
                s_band = n.get("band", "Unknown")
                s_auth = n.get("auth", "Unknown")
                ctx_parts.append(
                    f"- NEARBY SSID: '{s_name}', Signal: {s_sig}, Band: {s_band}, Security: {s_auth}"
                )
            if ctx_parts:
                wifi_context = (
                    "Live System Context - Wi-Fi Connection & Nearby Networks on this computer:\n"
                    + "\n".join(ctx_parts)
                    + "\n\n"
                )
        except Exception:
            _diagnostic_log.debug("Optional operation unavailable in cmd_chat")

    skills_context = ""
    skills_hint_arg = os.environ.get("PAI_SKILL_HINTS")
    if skills_hint_arg:
        try:
            skills_context = f"Relevant Learned Skills & Methodologies:\n{skills_hint_arg.strip()}\n\n"
        except Exception:
            _diagnostic_log.debug("Optional operation unavailable in cmd_chat")

    history_context = ""
    history_arg = getattr(args, "history", None) or os.environ.get("PAI_CHAT_HISTORY")
    if history_arg:
        try:
            turns = json.loads(history_arg)
            if isinstance(turns, list) and turns:
                formatted_turns = []
                for turn in turns[-6:]:
                    r = str(turn.get("role", "user")).capitalize()
                    c = str(turn.get("content", "")).strip()
                    if len(c) > 400:
                        c = c[:400] + "..."
                    formatted_turns.append(f"{r}: {c}")
                if formatted_turns:
                    history_context = (
                        "Prior Conversation Context (in-memory multi-turn session):\n"
                        + "\n".join(formatted_turns)
                        + "\n\n"
                    )
        except Exception:
            _diagnostic_log.debug("Optional operation unavailable in cmd_chat")

    from research.auto_memory import AutoMemoryManager, detect_memory_intent
    from research.stylometry import StylometryAnalyzer
    from research.thinking_engine import (
        assess_temporal_stability,
        detect_puzzle_or_constraints,
        enforce_commonmark_compliance,
        evaluate_clarification_vs_assumption,
        format_cognitive_system_prompt,
        parse_thinking_response,
    )

    # Check auto-memory intent (Anthropic Cowork auto-memory pattern)
    mem_mgr = AutoMemoryManager()
    mem_intent = detect_memory_intent(user_prompt)
    auto_saved_memory = None
    if mem_intent:
        m_type, m_key, m_content = mem_intent
        saved_entry = mem_mgr.save(mem_type=m_type, key=m_key, content=m_content)
        from dataclasses import asdict

        auto_saved_memory = asdict(saved_entry)
        if (
            not getattr(args, "json", False)
            and os.environ.get("PAI_SHELL_ACTIVE") != "1"
        ):
            print(f"🧠 Memory saved [{m_type.upper()}]: {m_content}")

    # Check temporal stability (OpenAI / Anthropic Search-First rule)
    temporal_eval = assess_temporal_stability(user_prompt)
    if temporal_eval.is_unstable and not time_sensitive:
        time_sensitive = True

    # Check puzzle & constraints (Claude Sonnet 3.7 constraint quoting rule)
    puzzle_eval = detect_puzzle_or_constraints(user_prompt)

    # Check clarification vs autonomous assumption (Anthropic Compass / OpenAI Agent Mode)
    clarification_eval = evaluate_clarification_vs_assumption(user_prompt)
    clarification_guidance = ""
    if clarification_eval.action == "assume" and clarification_eval.assumptions:
        clarification_guidance = f"\n<autonomous_assumption>Proceed with standard default: {'; '.join(clarification_eval.assumptions)}</autonomous_assumption>\n"
    elif clarification_eval.action == "clarify" and clarification_eval.questions:
        clarification_guidance = f"\n<clarification_protocol>Request is open-ended. If needed, ask these targeted questions: {'; '.join(clarification_eval.questions)}</clarification_protocol>\n"

    # Active memory & voice profile
    active_mem_ctx = mem_mgr.format_context_for_prompt()
    voice_prof = StylometryAnalyzer().load_profile()
    voice_ctx = (
        StylometryAnalyzer().format_voice_prompt(voice_prof) if voice_prof else ""
    )

    # Build cognitive system prompt using PAI Cognitive Engine v2
    assert model_name is not None
    cognitive_sys = format_cognitive_system_prompt(
        clock_context=clock_ctx,
        workspace_path=str(Path.cwd()),
        internet_enabled=False,
        memory_context=active_mem_ctx,
        skills_context=skills_context,
        history_context=history_context,
        user_voice_profile=voice_ctx,
        oververbosity=3,
        active_model=model_name,
        answer_profile=getattr(args, "answer_profile", "chat"),
    )
    puzzle_guidance = (
        f"\n<puzzle_guidance>{puzzle_eval.guidance}</puzzle_guidance>\n"
        if puzzle_eval.is_puzzle
        else ""
    )
    wifi_block = f"\n{wifi_context}" if wifi_context else ""

    chat_prompt = (
        f"{cognitive_sys}\n"
        f"{wifi_block}"
        f"{puzzle_guidance}"
        f"{clarification_guidance}\n"
        f"User Message:\n{user_prompt}\n"
    )

    raw_reply = None

    # Check if target model is a cloud model or virtual model (e.g. auto, fusion)
    from research.cloud_ai import is_cloud_model, query_cloud_ai

    if is_cloud_model(model_name):
        ok_cloud, res_cloud = query_cloud_ai(
            prompt=chat_prompt,
            model=model_name,
            temperature=getattr(args, "temperature", 0.0),
        )
        if ok_cloud:
            raw_reply = res_cloud
        else:
            if not getattr(args, "json", False):
                print(
                    f"[Notice] Cloud model '{model_name}' throttled or unavailable ({res_cloud}). Attempting local fallback...",
                    file=sys.stderr,
                )

    if raw_reply is None:
        target_local_model = model_name
        if is_cloud_model(model_name):
            from research.cloud_ai import resolve_local_virtual_model

            try:
                from research.router import ModelRouter

                local_router = ModelRouter()
                inst_m = list(local_router.candidates.keys())
            except Exception:
                inst_m = []
            target_local_model = resolve_local_virtual_model(model_name, inst_m)

        try:
            raw_reply = call_model_generate(
                model_name=target_local_model,
                prompt=chat_prompt,
                timeout=getattr(args, "model_timeout", None),
                temperature=getattr(args, "temperature", 0.0),
                seed=getattr(args, "seed", 42),
            )
        except Exception as e:
            err_lower = str(e).lower()
            is_timeout = "timeout" in err_lower or "timed out" in err_lower
            offline_tokens = (
                "is not running",
                "service is not running",
                "connection refused",
                "10061",
                "failed to establish a new connection",
                "hugur setup",
                "pai setup",
                "start ollama",
            )
            is_service_offline = any(tok in err_lower for tok in offline_tokens)
            disable_failover = os.environ.get(
                "PAI_DISABLE_CHAT_FAILOVER", ""
            ).strip().lower() in ("1", "true", "yes")
            # Resilient Model Failover: Only switch models when Ollama is reachable and failover is enabled.
            if not is_service_offline and not disable_failover:
                fallback_candidates = [
                    "qwen3.5:4b",
                    "qwen2.5-coder:1.5b",
                    "llama3.2:3b",
                    "llama3.2:1b",
                ]
                for fb_m in fallback_candidates:
                    if fb_m == model_name:
                        continue
                    try:
                        if not getattr(args, "json", False):
                            warn_msg = f"⚠️ Model '{model_name}' timed out or was unresponsive. Auto-switching to fallback model '{fb_m}'..."
                            try:
                                print(warn_msg, file=sys.stderr)
                            except UnicodeEncodeError:
                                print(
                                    warn_msg.replace("⚠️", "[WARN]")
                                    .encode("ascii", errors="replace")
                                    .decode("ascii"),
                                    file=sys.stderr,
                                )
                        raw_reply = call_model_generate(
                            model_name=fb_m,
                            prompt=chat_prompt,
                            timeout=getattr(args, "model_timeout", None) or 180.0,
                            temperature=getattr(args, "temperature", 0.0),
                            seed=getattr(args, "seed", 42),
                        )
                        if raw_reply and raw_reply.strip():
                            model_name = fb_m
                            break
                    except Exception as inner_e:
                        if any(tok in str(inner_e).lower() for tok in offline_tokens):
                            e = inner_e
                            break
                        continue

            if not raw_reply or not raw_reply.strip():
                return _emit_generator_error(args, e, is_timeout=is_timeout)

    # Extract <think> reasoning trace & enforce CommonMark compliance
    clean_reply, think_trace = parse_thinking_response(raw_reply)
    formatted_reply = enforce_commonmark_compliance(clean_reply)

    if getattr(args, "json", False):
        from dataclasses import asdict

        payload = {
            "success": True,
            "selected_model": model_name,
            "singlish_detected": singlish_detected,
            "time_sensitive_detected": time_sensitive,
            "route_reason_codes": route_reason_codes,
            "route_explanation": route_explanation,
            "prompt": user_prompt,
            "response": formatted_reply.strip(),
            "thinking": think_trace,
            "temporal_eval": asdict(temporal_eval)
            if "temporal_eval" in locals()
            else None,
            "puzzle_eval": asdict(puzzle_eval) if "puzzle_eval" in locals() else None,
            "clarification_eval": asdict(clarification_eval)
            if "clarification_eval" in locals()
            else None,
            "auto_saved_memory": auto_saved_memory
            if "auto_saved_memory" in locals()
            else None,
        }
        if time_sensitive:
            payload["notice"] = TIME_SENSITIVE_NOTICE
        print(json.dumps(payload, indent=2))
    else:
        if think_trace and os.environ.get("PAI_SHOW_THINKING") == "1":
            print(
                colorize(
                    f"--- [Thinking Trace] ---\n{think_trace}\n------------------------\n",
                    CYAN,
                    should_enable_color(),
                )
            )
        print(sanitize_terminal_output(formatted_reply.strip()))
        if time_sensitive:
            colored_notice = colorize(
                f"\nNotice: {TIME_SENSITIVE_NOTICE}", YELLOW, should_enable_color()
            )
            print(colored_notice)
    return 0


def cmd_memory(args: argparse.Namespace) -> int:
    """Manages persistent categorized auto-memory (user, feedback, project, reference)."""
    from dataclasses import asdict

    from research.auto_memory import AutoMemoryManager

    mgr = AutoMemoryManager()
    action = getattr(args, "memory_action", "list") or "list"
    m_type = getattr(args, "type", None)

    if action == "list":
        mems = mgr.list_all(mem_type=m_type)
        if getattr(args, "json", False):
            serializable = {k: [asdict(e) for e in v] for k, v in mems.items()}
            print(json.dumps(serializable, indent=2))
        else:
            print("=== HUGUR Persistent Auto-Memory ===")
            has_any = False
            for cat, entries in mems.items():
                if entries:
                    has_any = True
                    print(f"\n[{cat.upper()}] ({len(entries)} entries):")
                    for e in entries:
                        print(f"  * {e.key}: {e.content}")
            if not has_any:
                print(
                    "No memory entries found. Use 'hugur memory set' or say 'Remember that...' in chat."
                )
        return 0

    elif action == "set":
        k = getattr(args, "key", "").strip()
        c = getattr(args, "content", "").strip()
        t = m_type or "user"
        if not k or not c:
            print("Error: --key and --content are required for 'set'.", file=sys.stderr)
            return 1
        entry = mgr.save(mem_type=t, key=k, content=c)
        if getattr(args, "json", False):
            print(json.dumps(asdict(entry), indent=2))
        else:
            print(f"Memory saved [{t.upper()}]: '{k}' -> {c}")
        return 0

    elif action == "delete":
        k = getattr(args, "key", "").strip()
        t = m_type or "user"
        if not k:
            print("Error: --key is required for 'delete'.", file=sys.stderr)
            return 1
        ok = mgr.delete(mem_type=t, key=k)
        if getattr(args, "json", False):
            print(json.dumps({"success": ok, "key": k}))
        else:
            print(f"Memory entry '{k}' {'deleted.' if ok else 'not found.'}")
        return 0 if ok else 1

    elif action == "clear":
        mgr.clear(mem_type=m_type)
        print(
            f"Cleared memory for {'category ' + m_type if m_type else 'all categories'}."
        )
        return 0
    return 0


def cmd_voice(args: argparse.Namespace) -> int:
    """Manages user writing voice profile and stylometry."""
    from dataclasses import asdict

    from research.stylometry import StylometryAnalyzer

    analyzer = StylometryAnalyzer()
    action = getattr(args, "voice_action", "show") or "show"

    if action == "show":
        prof = analyzer.load_profile()
        if not prof:
            if getattr(args, "json", False):
                print(json.dumps({"profile": None}))
            else:
                print(
                    "No writing voice profile configured. Run 'hugur voice setup' with text samples to create one."
                )
            return 0
        if getattr(args, "json", False):
            print(json.dumps(asdict(prof), indent=2))
        else:
            print("=== HUGUR Writing Voice Profile ===")
            print(f"User ID: {prof.user_id} (Analyzed samples: {prof.sample_count})")
            print(
                f"Mean Sentence Length: {prof.metrics.mean_sentence_length} words (stdev: ±{prof.metrics.stdev_sentence_length})"
            )
            print(
                f"Contraction Rate: {prof.metrics.contraction_rate_per_100}% | Vocabulary Richness (TTR): {prof.metrics.type_token_ratio}"
            )
            print("\nStyle Guidelines:")
            for g in prof.guidelines:
                print(f"  - {g}")
            if prof.forbidden_words:
                print(
                    f"\nFiltered AI Cliches: {', '.join(prof.forbidden_words[:8])}..."
                )
        return 0

    elif action == "setup":
        samples: list[str] = []
        samples_dir = getattr(args, "dir", None)
        sample_text = getattr(args, "text", None)

        if sample_text:
            samples.append(sample_text)
        if samples_dir and Path(samples_dir).is_dir():
            for f in Path(samples_dir).glob("*.txt"):
                try:
                    samples.append(f.read_text(encoding="utf-8"))
                except Exception:
                    _diagnostic_log.debug("Optional operation unavailable in cmd_voice")

        if not samples:
            print(
                "Error: Please provide writing samples via --text or --dir containing .txt files.",
                file=sys.stderr,
            )
            return 1

        prof = analyzer.analyze_samples(samples)
        p = analyzer.save_profile(prof)
        if getattr(args, "json", False):
            print(json.dumps(asdict(prof), indent=2))
        else:
            print(
                f"Voice Profile analyzed from {len(samples)} samples and saved to: {p}"
            )
            print(f"Mean sentence length: {prof.metrics.mean_sentence_length} words.")
        return 0
    return 0


def cmd_cowork(args: argparse.Namespace) -> int:
    """Coordinates PAI Cowork tasks and connected folders."""
    from dataclasses import asdict

    from research.cowork import ConnectedFoldersManager, CoworkOrchestrator

    orchestrator = CoworkOrchestrator()
    folders_mgr = ConnectedFoldersManager()
    action = getattr(args, "cowork_action", "list") or "list"

    if action == "list":
        tasks = orchestrator.list_tasks(limit=15)
        if getattr(args, "json", False):
            print(json.dumps([asdict(t) for t in tasks], indent=2))
        else:
            print("=== HUGUR Cowork Tasks ===")
            if not tasks:
                print(
                    'No cowork tasks found. Create one using \'hugur cowork new --title "..." --goal "..."\''
                )
            for t in tasks:
                print(f"[{t.status}] ID: {t.task_id} | {t.title}")
                print(f"    Goal: {t.goal[:80]}...")
                print(
                    f"    Checklist: {sum(1 for i in t.checklist if i.get('completed'))}/{len(t.checklist)} steps completed"
                )
        return 0

    elif action == "new":
        title = getattr(args, "title", "Task").strip()
        goal = getattr(args, "goal", "").strip()
        folder = getattr(args, "folder", "").strip() or None
        if not goal:
            print("Error: --goal is required for 'new'.", file=sys.stderr)
            return 1
        task = orchestrator.start_task(title=title, goal=goal, workspace_dir=folder)
        if getattr(args, "json", False):
            print(json.dumps(asdict(task), indent=2))
        else:
            print(f"Dispatched Cowork Task #{task.task_id}: '{title}'")
            print(f"Workspace: {task.workspace_dir}")
        return 0

    elif action in ("folders", "mount"):
        if action == "mount":
            folder_path = getattr(args, "folder", "").strip()
            name = getattr(args, "name", "").strip() or None
            if not folder_path:
                print("Error: --folder is required for 'mount'.", file=sys.stderr)
                return 1
            try:
                cf = folders_mgr.connect_folder(folder_path, name=name)
                print(f"Mounted folder '{cf.name}' ({cf.folder_id}) at: {cf.host_path}")
            except Exception as e:
                print(f"Error mounting folder: {e}", file=sys.stderr)
                return 1
            return 0
        else:
            folders = folders_mgr.list_folders()
            if getattr(args, "json", False):
                print(json.dumps([asdict(f) for f in folders], indent=2))
            else:
                print("=== Connected Workspace Folders ===")
                if not folders:
                    print(
                        "No folders mounted. Mount one with 'hugur cowork mount --folder <path>'"
                    )
                for f in folders:
                    print(f"  * [{f.folder_id}] {f.name} -> {f.host_path}")
            return 0

    return 0


def cmd_council(args: argparse.Namespace) -> int:
    """Executes Perplexity-style multi-model deliberation and consensus synthesis."""
    from research.council import ModelCouncilRunner

    prompt = getattr(args, "prompt", "").strip()
    if not prompt:
        print("Error: Council prompt cannot be empty.", file=sys.stderr)
        return 1

    models_arg = getattr(args, "models", None)
    models_list = (
        [m.strip() for m in models_arg.split(",") if m.strip()] if models_arg else None
    )

    if not getattr(args, "json", False) and os.environ.get("PAI_SHELL_ACTIVE") != "1":
        print("🏛️ Convening HUGUR Model Council...")

    runner = ModelCouncilRunner()
    result = runner.run(prompt=prompt, models=models_list)

    if getattr(args, "json", False):
        from dataclasses import asdict

        print(json.dumps(asdict(result), indent=2, ensure_ascii=False))
    else:
        print(result.formatted_markdown)
    return 0


def cmd_setup(args: argparse.Namespace) -> int:
    """Hardware survey, model fit analysis, and setup engine (Milestone P6)."""
    from research import pai_setup

    return pai_setup.run_setup(args)


def cmd_cloud(args) -> int:
    """Manages 3rd-party Cloud AI providers, keys, and quota status."""
    from research.cloud_ai import (
        add_provider_key,
        format_cloud_status,
        list_available_cloud_models,
        load_cloud_config,
        mask_cloud_config,
        remove_provider_key,
        set_active_cloud_model,
        test_provider_connection,
    )

    action = getattr(args, "cloud_action", "status")
    as_json = getattr(args, "json", False)

    if action == "status":
        if as_json:
            cfg = mask_cloud_config(load_cloud_config())
            models = list_available_cloud_models()
            print(json.dumps({"config": cfg, "models": models}, indent=2))
        else:
            print(format_cloud_status())
        return 0

    elif action == "list":
        models = list_available_cloud_models()
        if as_json:
            print(json.dumps(models, indent=2))
        else:
            print("\nAvailable Cloud & Virtual Models:")
            for m in models:
                active_str = " (ACTIVE)" if m.get("is_active") else ""
                key_str = " [READY]" if m.get("has_key") else " [NO KEY]"
                print(
                    f"  - {m['model']:<36} {m['display_provider']:<22} {key_str}{active_str}"
                )
        return 0

    elif action == "set-key":
        prov = getattr(args, "provider", "").strip().lower()
        key = getattr(args, "key", "").strip()
        if not prov or not key:
            print(
                "Error: Both --provider and --key are required for set-key.",
                file=sys.stderr,
            )
            return 1
        ok = add_provider_key(prov, key)
        if ok:
            print(f"API key successfully registered for '{prov}'.")
            return 0
        else:
            print(f"API key already registered for '{prov}'.")
            return 0

    elif action == "remove-key":
        prov = getattr(args, "provider", "").strip().lower()
        key = getattr(args, "key", "").strip()
        if not prov or not key:
            print(
                "Error: Both --provider and --key are required for remove-key.",
                file=sys.stderr,
            )
            return 1
        ok = remove_provider_key(prov, key)
        if ok:
            print(f"Key removed for '{prov}'.")
            return 0
        else:
            print(f"Key not found for '{prov}'.", file=sys.stderr)
            return 1

    elif action == "model":
        mod = getattr(args, "model", "").strip()
        if not mod:
            print("Error: --model <model_name> is required.", file=sys.stderr)
            return 1
        ok = set_active_cloud_model(mod)
        if ok:
            print(f"Active cloud model set to '{mod}'.")
            return 0
        else:
            print(f"Failed to set model '{mod}'.", file=sys.stderr)
            return 1

    elif action == "test":
        prov = getattr(args, "provider", "").strip().lower()
        if not prov:
            print(
                "Error: --provider <provider_name> is required for test.",
                file=sys.stderr,
            )
            return 1
        key = getattr(args, "key", None)
        ok, msg, lat = test_provider_connection(prov, key)
        if ok:
            print(f"SUCCESS: {msg}")
            return 0
        else:
            print(f"FAILED: {msg}", file=sys.stderr)
            return 1

    return 0
