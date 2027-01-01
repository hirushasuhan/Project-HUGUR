# ruff: noqa: E402
"""Writing tools (AI detect, humanize, grammar, plagiarism, extract) HTTP controllers."""

from __future__ import annotations

import base64
import os
import re
import sys
from typing import Any

sys.dont_write_bytecode = True

from ..chat_pipeline import (
    _execute_local_ollama_query,
)
from ..lazy import (
    AIDetector,
    GrammarChecker,
    OllamaLogprobScorer,
    PlagiarismChecker,
    TextHumanizer,
    has_usable_cloud_keys,
    ingest,
    is_cloud_model,
    is_internet_enabled,
    query_cloud_ai,
    resolve_local_virtual_model,
    search_web,
)
from ..logging_store import (
    _log,
)
from ..models_service import (
    get_all_installed_local_models,
    get_current_model,
)
from ..system_service import (
    _call_cloud_chat_with_fallback,
    _can_route_model_via_cloud,
    parse_uploaded_file_content,
)


def _parse_protected_terms(raw_terms: Any) -> list[str]:
    if isinstance(raw_terms, str):
        parts = [p.strip() for p in re.split(r"[,;\n]+", raw_terms) if p.strip()]
        return parts[:50]
    if isinstance(raw_terms, list):
        parts = [str(p).strip() for p in raw_terms if str(p).strip()]
        return parts[:50]
    return []


def _pick_humanizer_local_model() -> tuple[str | None, bool]:
    """Select the highest-fluency fast local Ollama model for prose humanization."""
    try:
        models_list, ollama_online = get_all_installed_local_models()
    except Exception:
        return None, False
    if not ollama_online or not models_list:
        return None, False
    inst_names = [m["name"] for m in models_list if m.get("model_type") != "image"]
    if not inst_names:
        return None, ollama_online
    active_m = (get_current_model() or "").strip()
    low_active = active_m.lower()
    # Only honor active_m directly if user chose a non-tiny general prose model (skip 1b/3b/vision/coder/r1/e2b defaults)
    weak_or_special = (
        "llava",
        "moondream",
        "bakllava",
        "coder",
        "deepseek-r1",
        "llama3.2:1b",
        "llama3.2:3b",
        "gemma4:e2b",
    )
    if (
        active_m
        and low_active not in ("auto", "auto:smart", "auto:fast", "fusion")
        and not is_cloud_model(active_m)
        and active_m in inst_names
        and not any(v in low_active for v in weak_or_special)
    ):
        return active_m, True
    low_map = {n.lower(): n for n in inst_names}
    for pref in ("mistral:7b", "qwen3.5:4b", "llama3.2:3b", "llama3.2:1b"):
        if pref in low_map:
            return low_map[pref], True
    return resolve_local_virtual_model("auto:smart", inst_names), True


def _run_humanizer_llm(
    handler,
    sys_prompt: str,
    user_prompt: str,
    temperature: float = 0.78,
) -> tuple[bool, str]:
    active_m = get_current_model()
    use_cloud = _can_route_model_via_cloud(active_m)
    if use_cloud:
        try:
            ok, reply = query_cloud_ai(
                prompt=f"{sys_prompt}\n\n{user_prompt}",
                model=active_m,
                temperature=temperature,
                max_tokens=1600,
            )
            if ok and str(reply).strip():
                return True, reply
        except Exception:
            _log.debug(
                "PAIBridgeHandler._run_humanizer_llm (line 6144) suppressed exception",
                exc_info=True,
            )
    loc_m, ollama_ok = _pick_humanizer_local_model()
    if ollama_ok and loc_m:
        try:
            ok_loc, rep_loc = _execute_local_ollama_query(
                loc_m,
                f"{sys_prompt}\n\n{user_prompt}",
                temperature=temperature,
                num_ctx=2048,
                timeout=45.0,
            )
            if ok_loc and str(rep_loc).strip():
                return True, rep_loc
        except Exception:
            _log.debug(
                "PAIBridgeHandler._run_humanizer_llm (line 6158) suppressed exception",
                exc_info=True,
            )
    if is_internet_enabled() and (use_cloud or has_usable_cloud_keys()):
        try:
            ok_c, reply_c, _, _ = _call_cloud_chat_with_fallback(
                active_m, user_prompt, history=[], system_prompt=sys_prompt
            )
            if ok_c and str(reply_c).strip():
                return True, reply_c
        except Exception:
            _log.debug(
                "PAIBridgeHandler._run_humanizer_llm (line 6167) suppressed exception",
                exc_info=True,
            )
    return False, ""


def handle_tools_status(handler: Any) -> None:
    loc_m, ollama_ok = _pick_humanizer_local_model()
    cloud_ready = bool(is_internet_enabled() and has_usable_cloud_keys())
    active_m = get_current_model()
    logprob_m = OllamaLogprobScorer.pick_fast_model(timeout=0.5) if ollama_ok else None
    hybrid_ready = bool((ollama_ok and loc_m) or cloud_ready)
    handler._send_json(
        {
            "success": True,
            "ollama_online": ollama_ok,
            "cloud_ready": cloud_ready,
            "active_model": active_m,
            "humanizer_model": active_m
            if (cloud_ready and is_cloud_model(active_m))
            else loc_m,
            "logprob_model": logprob_m,
            "recommended_mode": "hybrid" if hybrid_ready else "deterministic",
        }
    )


def handle_tools_detect(handler: Any, body: dict[str, Any]) -> None:
    text = str(body.get("text", ""))
    if not text.strip():
        handler._send_json(
            {"success": False, "error": "Input text is required."}, status=400
        )
        return
    if len(text) > handler._MAX_TOOL_TEXT_CHARS:
        handler._send_json(
            {
                "success": False,
                "error": f"Input text exceeds {handler._MAX_TOOL_TEXT_CHARS:,} character cap.",
            },
            status=400,
        )
        return
    use_probe = (os.environ.get("PAI_DISABLE_OLLAMA_PROBE", "") != "1") and bool(
        body.get("use_logprob_probe", True)
    )
    try:
        report = AIDetector.analyze(text, allow_ollama_probe=use_probe)
        handler._send_json({"success": True, **report})
    except Exception as exc:
        handler._send_json({"success": False, "error": str(exc)}, status=500)


def handle_tools_humanize(handler: Any, body: dict[str, Any]) -> None:
    text = str(body.get("text", ""))
    if not text.strip():
        handler._send_json(
            {"success": False, "error": "Input text is required."}, status=400
        )
        return
    if len(text) > handler._MAX_TOOL_TEXT_CHARS:
        handler._send_json(
            {
                "success": False,
                "error": f"Input text exceeds {handler._MAX_TOOL_TEXT_CHARS:,} character cap.",
            },
            status=400,
        )
        return
    mode = str(body.get("mode", "hybrid") or "hybrid").strip().lower()
    tone = str(body.get("tone", "academic") or "academic").strip().lower()
    strength = str(body.get("strength", "balanced") or "balanced").strip().lower()
    protected_terms = _parse_protected_terms(body.get("protected_terms"))
    voice_sample = str(body.get("voice_sample", "") or "")[:2000]
    use_probe = (os.environ.get("PAI_DISABLE_OLLAMA_PROBE", "") != "1") and bool(
        body.get("use_logprob_probe", True)
    )

    llm_cb = None
    secret_blocked_note = None
    if mode in ("hybrid", "auto"):
        mode = "hybrid"
        sec_findings = ingest.scan_secret_content(
            text, file_path="tools_humanize_input.txt"
        )
        if sec_findings:
            mode = "deterministic"
            secret_blocked_note = (
                "Secret-like pattern detected in input; Hybrid cloud/LLM pass bypassed "
                "and switched to local deterministic mode."
            )
        else:

            def llm_cb(sys_p, usr_p, temp=0.78):
                return _run_humanizer_llm(
                    handler, sys_p, usr_p, temperature=float(temp)
                )

    try:
        res = TextHumanizer.humanize(
            text=text,
            mode=mode,
            tone=tone,
            strength=strength,
            protected_terms=protected_terms,
            voice_sample=voice_sample,
            llm_callback=llm_cb,
            allow_ollama_probe=use_probe,
        )
        if secret_blocked_note:
            res["fallback_note"] = secret_blocked_note
        handler._send_json(res)
    except Exception as exc:
        handler._send_json({"success": False, "error": str(exc)}, status=500)


def handle_tools_grammar(handler: Any, body: dict[str, Any]) -> None:
    text = str(body.get("text", ""))
    if not text.strip():
        handler._send_json(
            {"success": False, "error": "Input text is required."}, status=400
        )
        return
    if len(text) > handler._MAX_TOOL_TEXT_CHARS:
        handler._send_json(
            {
                "success": False,
                "error": f"Input text exceeds {handler._MAX_TOOL_TEXT_CHARS:,} character cap.",
            },
            status=400,
        )
        return
    tone = str(body.get("tone", "standard") or "standard").strip().lower()
    use_llm = bool(body.get("use_llm", True))
    llm_cb = None
    if use_llm:
        sec_findings = ingest.scan_secret_content(
            text, file_path="tools_grammar_input.txt"
        )
        if not sec_findings:

            def llm_cb(sys_p, usr_p, temp=0.1):
                return _run_humanizer_llm(
                    handler, sys_p, usr_p, temperature=float(temp)
                )

    try:
        res = GrammarChecker.analyze(text=text, tone=tone, llm_callback=llm_cb)
        handler._send_json(res)
    except Exception as exc:
        handler._send_json({"success": False, "error": str(exc)}, status=500)


def handle_tools_plagiarism(handler: Any, body: dict[str, Any]) -> None:
    text = str(body.get("text", ""))
    if not text.strip():
        handler._send_json(
            {"success": False, "error": "Input text is required."}, status=400
        )
        return
    if len(text) > handler._MAX_TOOL_TEXT_CHARS:
        handler._send_json(
            {
                "success": False,
                "error": f"Input text exceeds {handler._MAX_TOOL_TEXT_CHARS:,} character cap.",
            },
            status=400,
        )
        return
    reference_text = str(body.get("reference_text", "") or "")[
        : handler._MAX_TOOL_TEXT_CHARS
    ]
    allow_web = bool(body.get("allow_web", True))
    sec_findings = ingest.scan_secret_content(
        text, file_path="tools_plagiarism_input.txt"
    )

    web_results: list[dict[str, Any]] = []
    web_checked = False
    status_note = ""
    if sec_findings:
        status_note = "Secret-like pattern detected; live web plagiarism search bypassed for safety."
    elif allow_web and is_internet_enabled():
        queries = PlagiarismChecker.extract_search_queries(text, max_queries=3)
        for q in queries:
            try:
                ok_w, _msg_w, res_w = search_web(q)
                if ok_w and isinstance(res_w, list):
                    web_results.extend(res_w[:5])
                    web_checked = True
            except Exception:
                _log.debug(
                    "PAIBridgeHandler._handle_tools_plagiarism (line 6308) suppressed exception",
                    exc_info=True,
                )
        if not web_checked:
            status_note = "Live web search returned no snippets; checked local n-gram & paraphrase overlap."
    elif not is_internet_enabled():
        status_note = "Offline Mode active; checked local n-gram & paraphrase overlap (enable Internet for live web check)."

    try:
        res = PlagiarismChecker.check_originality(
            text=text,
            reference_text=reference_text,
            web_results=web_results,
            web_checked=web_checked,
            status_note=status_note or None,
        )
        handler._send_json(res)
    except Exception as exc:
        handler._send_json({"success": False, "error": str(exc)}, status=500)


def handle_tools_extract_file(handler: Any, body: dict[str, Any]) -> None:

    fname = (
        str(body.get("name") or body.get("filename") or "document.txt").strip()
        or "document.txt"
    )
    ext = os.path.splitext(fname)[1].lower().lstrip(".")
    if ext in ("png", "jpg", "jpeg", "webp", "gif", "bmp"):
        handler._send_json(
            {
                "success": False,
                "error": "Image files are not supported here. Upload PDF, DOCX, TXT, MD, or CSV.",
            },
            status=400,
        )
        return
    b64_data = str(body.get("base64") or body.get("data") or "")
    if b64_data:
        if "," in b64_data:
            b64_data = b64_data.split(",", 1)[1]
        if len(b64_data) > 14 * 1024 * 1024:
            handler._send_json(
                {"success": False, "error": "Uploaded file exceeds 10 MiB limit."},
                status=400,
            )
            return
        try:
            raw_bytes = base64.b64decode(b64_data)
        except Exception as exc:
            handler._send_json(
                {"success": False, "error": f"Invalid base64 payload: {exc}"},
                status=400,
            )
            return
    else:
        raw_bytes = str(body.get("content", "") or "").encode("utf-8")

    if not raw_bytes:
        handler._send_json(
            {"success": False, "error": "Uploaded file is empty."}, status=400
        )
        return
    if len(raw_bytes) > 10 * 1024 * 1024:
        handler._send_json(
            {"success": False, "error": "Uploaded file exceeds 10 MiB limit."},
            status=400,
        )
        return

    res = parse_uploaded_file_content(
        fname, raw_bytes, max_chars=handler._MAX_TOOL_TEXT_CHARS
    )
    if not res.get("success") or not str(res.get("content", "")).strip():
        handler._send_json(
            {
                "success": False,
                "error": res.get("error")
                or f"Could not extract readable text from {fname}.",
            },
            status=400,
        )
        return
    extracted = str(res["content"]).strip()
    words = extracted.split()
    res["word_count"] = len(words)
    handler._send_json(res)
