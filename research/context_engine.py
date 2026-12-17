"""Context Engineering Engine & Progressive Agent Tool-Use Loop for PAI.

Implements:
  - ContextWindowAssembler: Token-budget-aware prompt layout preserving static KV-prefix ordering,
    allocating bounded slices for <learned_skills>, <mcp_tool_index>, <persistent_memory>,
    <attached_resources>, <grounded_web_context>, <project_codebase_files>, and <conversation_history>
    with automatic Observation Masking of bulky historical tool/web payloads.
  - AgentToolLoop: Progressive Tool Discovery + execution loop across Cloud native & local Ollama
    JSON-ReAct protocols, propagating taint, enforcing ToolBroker/MCPHubManager HITL gates,
    recording CRASH reasoning steps, and returning an inline Tool Timeline trace.
"""

from __future__ import annotations

import json
import os
import re
import stat
import threading
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

if __package__ == "research":
    from research import (
        crash_reasoning_mcp,
        ingest,
        mcp_hub,
        model_resource_manager,
        prompt_optimizer,
    )
    from research.capabilities import PermissionDenied, ToolRequest
    from research.thinking_engine import ContextBudget
else:
    import crash_reasoning_mcp
    import ingest
    import mcp_hub
    import model_resource_manager
    import prompt_optimizer
    from capabilities import PermissionDenied, ToolRequest
    from thinking_engine import ContextBudget


def estimate_tokens(text: str) -> int:
    """Fast cross-model token approximation (~4 UTF-8 chars per token)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


@dataclass
class ContextTelemetry:
    num_ctx: int
    tier: str
    total_tokens_est: int
    utilization_pct: float
    compacted_turns: int
    sections: Dict[str, int] = field(default_factory=dict)
    context_mode: str = "chat"
    kv_prefix_chars: int = 0
    saved_tokens_est: int = 0
    ccr_refs: List[str] = field(default_factory=list)
    topic_decision: str = "same_topic"
    topic_id: str = "main"
    workspace_attached: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class ContextWindowAssembler:
    """Packs prompt layers into `ContextBudget.num_ctx` with Observation Masking, Strategic Compaction & KV stability."""

    @staticmethod
    def compact_history_with_observation_masking(
        history_turns: List[Dict[str, str]],
        max_chars: int = 5600,
        recent_full_turns: int = 4,
        bulky_threshold: int = 1100,
    ) -> Tuple[str, int]:
        """Compacts older verbose tool/code outputs and summarizes prior phases when turns grow long."""
        if not history_turns:
            return "", 0
        compacted_count = 0
        total = len(history_turns)
        older_summaries: List[str] = []
        rendered: List[str] = []

        # Strategic phase compaction: keep recent 4 messages (2 exchanges) verbatim; condense earlier turns up to 14 bullets
        use_phase_summary = total >= 5
        recent_cutoff = max(0, total - max(2, recent_full_turns))

        mask_cutoff = max(0, total - min(2, recent_full_turns))

        for idx, turn in enumerate(history_turns):
            role = str(turn.get("role", "user")).capitalize()
            content = str(turn.get("content", "")).strip()
            is_older = idx < recent_cutoff
            if use_phase_summary and is_older:
                snippet = re.sub(r"\s+", " ", content)[:240].strip()
                if snippet:
                    older_summaries.append(f"- {role}: {snippet}")
                compacted_count += 1
                continue
            if idx < mask_cutoff and len(content) > bulky_threshold:
                content, meta = prompt_optimizer.smart_crush_text(
                    content,
                    max_chars=max(560, bulky_threshold),
                    label=f"turn_{idx}",
                )
                compacted_count += 1
            rendered.append(f"{role}: {content}")

        parts_out: List[str] = []
        if older_summaries:
            summary_block = (
                "<compacted_phase_summary>\n"
                + "\n".join(older_summaries[-14:])
                + "\n</compacted_phase_summary>"
            )
            parts_out.append(summary_block)
        if rendered:
            parts_out.append("\n".join(rendered))

        joined = "\n\n".join(parts_out)
        if len(joined) > max_chars:
            joined = (
                "... [earlier turns truncated to fit context budget] ...\n"
                + joined[-(max_chars - 60) :]
            )
        return joined, compacted_count

    @classmethod
    def assemble(
        cls,
        budget: ContextBudget,
        cognitive_system_prompt: str,
        user_query: str,
        tool_index_prompt: str = "",
        attached_resources: str = "",
        grounding_context: str = "",
        project_context: str = "",
        extra_guidance: str = "",
        history_turns: Optional[List[Dict[str, str]]] = None,
        budget_shares: Optional[Dict[str, float]] = None,
        context_mode: str = "chat",
        topic_decision: str = "same_topic",
        topic_id: str = "main",
    ) -> Tuple[str, ContextTelemetry]:
        """Assembles prompt sections strictly bounded within `budget.num_ctx` tokens."""
        max_total_chars = max(
            4000, (budget.num_ctx - min(budget.max_tokens, budget.num_ctx // 3)) * 4
        )
        sys_str = cognitive_system_prompt.strip()
        usr_str = user_query.strip()
        remaining = max(1200, max_total_chars - len(sys_str) - len(usr_str) - 256)

        op_idx = sys_str.find("<operational_parameters>")
        kv_prefix_chars = op_idx if op_idx > 0 else len(sys_str)

        sections: Dict[str, int] = {
            "system_core": estimate_tokens(sys_str),
            "user_query": estimate_tokens(usr_str),
        }
        shares = budget_shares or {}

        saved_tokens_est = 0
        ccr_refs: List[str] = []

        effective_history = (
            [] if topic_decision == "isolated_side_branch" else (history_turns or [])
        )
        # Reserve headroom for recent conversation history before RAG/tools consume the entire budget
        history_reserve = min(int(remaining * 0.35), 2400) if effective_history else 0
        allocatable = max(400, remaining - history_reserve)

        def _take(label: str, raw: str, share: float) -> str:
            nonlocal allocatable, saved_tokens_est
            clean = (raw or "").strip()
            if not clean or allocatable <= 120:
                return ""
            cap = min(allocatable, max(300, int(allocatable * share)))
            if len(clean) > cap:
                clipped, crush_meta = prompt_optimizer.smart_crush_text(
                    clean, query=usr_str, max_chars=cap, label=label
                )
                saved_tokens_est += int(crush_meta.get("saved_tokens_est", 0))
                if crush_meta.get("ccr_ref"):
                    ccr_refs.append(str(crush_meta["ccr_ref"]))
            else:
                clipped = clean
            allocatable -= len(clipped)
            sections[label] = estimate_tokens(clipped)
            return clipped

        tool_blk = _take(
            "mcp_tool_index", tool_index_prompt, float(shares.get("tool", 0.18))
        )
        res_blk = _take(
            "attached_resources", attached_resources, float(shares.get("res", 0.22))
        )
        web_blk = _take(
            "grounded_web", grounding_context, float(shares.get("web", 0.25))
        )
        proj_blk = _take(
            "project_files", project_context, float(shares.get("proj", 0.45))
        )

        hist_budget_chars = max(600, allocatable + history_reserve)
        hist_text, compacted_turns = cls.compact_history_with_observation_masking(
            effective_history,
            max_chars=hist_budget_chars,
        )
        if hist_text:
            sections["history"] = estimate_tokens(hist_text)

        # Enforce Overmind reserve_output() + 4-stage Context Pressure Cascader + canonical Zone-2 order
        if os.environ.get("HUGUR_CANONICAL_PREFIX_ORDER", "1") != "0":
            cascade = model_resource_manager.enforce_context_budget_with_cascade(
                sections={
                    "system": sys_str,
                    "mcp_tool_index": tool_blk,
                    "attached_resources": res_blk,
                    "grounded_web": web_blk,
                    "project_files": proj_blk,
                    "history": hist_text,
                    "extra_guidance": extra_guidance.strip(),
                    "user_query": usr_str,
                },
                deployed_n_ctx=max(1024, int(budget.num_ctx)),
                max_output_tokens=min(
                    int(budget.max_tokens), max(512, int(budget.num_ctx) // 3)
                ),
            )
            c_sec = cascade["sections"]
            tool_blk = c_sec["mcp_tool_index"]
            res_blk = c_sec["attached_resources"]
            web_blk = c_sec["grounded_web"]
            proj_blk = c_sec["project_files"]
            hist_text = c_sec["history"]

        parts = [sys_str]
        if tool_blk:
            parts.append(f"<mcp_tool_index>\n{tool_blk}\n</mcp_tool_index>")
        if res_blk:
            parts.append(f"<attached_resources>\n{res_blk}\n</attached_resources>")
        if web_blk:
            parts.append(f"<grounded_web_context>\n{web_blk}\n</grounded_web_context>")
        if proj_blk:
            parts.append(
                f"<project_codebase_files>\n{proj_blk}\n</project_codebase_files>"
            )
        if hist_text:
            parts.append(
                f"<recent_conversation_context>\n{hist_text}\n</recent_conversation_context>"
            )
        if extra_guidance.strip():
            parts.append(extra_guidance.strip())
        parts.append(f"User Query:\n{usr_str}")

        assembled = "\n\n".join(parts)
        total_tok = estimate_tokens(assembled)
        util = round(min(100.0, (total_tok / max(1, budget.num_ctx)) * 100.0), 1)
        telemetry = ContextTelemetry(
            num_ctx=budget.num_ctx,
            tier=budget.tier,
            total_tokens_est=total_tok,
            utilization_pct=util,
            compacted_turns=compacted_turns,
            sections=sections,
            context_mode=context_mode,
            kv_prefix_chars=kv_prefix_chars,
            saved_tokens_est=saved_tokens_est,
            ccr_refs=ccr_refs,
            topic_decision=topic_decision,
            topic_id=topic_id,
            workspace_attached=bool(proj_blk),
        )
        return assembled, telemetry


_RETRIEVAL_EXCLUDED_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        "dist",
        "build",
        "target",
        ".pai",
        ".idea",
        ".vscode",
        "coverage",
        ".pytest_cache",
    }
)
_RETRIEVAL_CODE_EXTS = frozenset(
    {
        ".py",
        ".js",
        ".ts",
        ".tsx",
        ".jsx",
        ".html",
        ".css",
        ".rs",
        ".sql",
        ".json",
        ".md",
    }
)
_SYMBOL_DEF_RE = re.compile(
    r"^\s*(?:def|async\s+def|class|function|const|export\s+(?:default\s+)?(?:function|class|const)|fn|struct|impl)\s+([A-Za-z_][A-Za-z0-9_]*)",
    re.MULTILINE,
)
_IMPORT_REF_RE = re.compile(
    r"(?:from\s+([A-Za-z0-9_.]+)\s+import|import\s+([A-Za-z0-9_.,\s]+)|from\s+['\"]\.\/([^'\"]+)['\"])"
)

_RETRIEVAL_MAX_FILE_BYTES = 512_000
_RETRIEVAL_CACHE_MAX_ENTRIES = 2000


@dataclass(frozen=True, slots=True)
class _CachedFileEntry:
    """Compact, immutable stat-validated cache record for workspace retrieval."""

    stat_sig: Tuple[int, int, int]  # (st_mtime_ns, st_size, st_ino)
    rejected: bool = False
    reject_reason: str = ""
    rel: str = ""
    rel_low: str = ""
    stem: str = ""
    ext: str = ""
    text_len: int = 0
    head_low: str = ""
    snippet_2800: str = ""
    symbols: Tuple[str, ...] = ()
    sym_low: str = ""
    imports: Tuple[str, ...] = ()


class _CandidateIndexCache:
    """Thread-safe bounded LRU cache keyed by normalized file path and validated by os.lstat."""

    def __init__(self, max_entries: int = _RETRIEVAL_CACHE_MAX_ENTRIES) -> None:
        self._max_entries = max(1, int(max_entries))
        self._lock = threading.RLock()
        self._entries: OrderedDict[str, _CachedFileEntry] = OrderedDict()

    def get(
        self, key: str, stat_sig: Tuple[int, int, int]
    ) -> Optional[_CachedFileEntry]:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry.stat_sig != stat_sig:
                self._entries.pop(key, None)
                return None
            self._entries.move_to_end(key)
            return entry

    def put(self, key: str, entry: _CachedFileEntry) -> None:
        with self._lock:
            self._entries[key] = entry
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


_WORKSPACE_CANDIDATE_CACHE = _CandidateIndexCache(
    max_entries=_RETRIEVAL_CACHE_MAX_ENTRIES
)


def clear_workspace_context_cache() -> None:
    """Clears the in-memory workspace retrieval candidate index cache."""
    _WORKSPACE_CANDIDATE_CACHE.clear()


def iterative_retrieve_workspace_context(
    folder_path: Path,
    query: str = "",
    max_chars: int = 12000,
    max_cycles: int = 3,
) -> str:
    """4-pass progressive workspace retrieval (DISPATCH -> EVALUATE -> REFINE -> PACK).

    Preserves all symlink/reparse-point checks, secret-file filtering, secret-content scanning,
    and nonce-wrapped <untrusted_content> boundaries while prioritizing high-relevance files.
    """
    if not folder_path.is_dir() or ingest._is_symlink_or_reparse(str(folder_path)):
        return ""

    # Pass 1 (DISPATCH): Discover safe files + extract lightweight symbol indexes
    candidates: List[Dict[str, Any]] = []
    folder_str = os.fspath(folder_path)
    for root, dirs, files in os.walk(folder_path, followlinks=False):
        dirs[:] = [
            d
            for d in sorted(dirs)
            if d.lower() not in _RETRIEVAL_EXCLUDED_DIRS
            and not d.startswith(".")
            and not ingest.is_junk_dir(d)
            and not ingest._is_symlink_or_reparse(os.path.join(root, d))
        ]
        rel_root = os.path.relpath(root, folder_str)
        rel_prefix = "" if rel_root == "." else rel_root.replace("\\", "/") + "/"
        for fname in sorted(files):
            p_str = os.path.join(root, fname)
            if ingest._is_symlink_or_reparse(p_str):
                continue
            if ingest.is_secret_file(p_str) or fname.lower() in (
                ".env",
                "cloud_ai.json",
                "credentials.json",
                "tokens.json",
            ):
                continue
            stem_raw, ext_raw = os.path.splitext(fname)
            ext_low = ext_raw.lower()
            if ext_low not in _RETRIEVAL_CODE_EXTS:
                continue
            try:
                st = os.lstat(p_str)
                if not stat.S_ISREG(st.st_mode):
                    continue
                stat_sig = (st.st_mtime_ns, st.st_size, st.st_ino)
                cache_key = os.path.normcase(os.path.abspath(p_str))
                rel_str = rel_prefix + fname

                entry = _WORKSPACE_CANDIDATE_CACHE.get(cache_key, stat_sig)
                if entry is None:
                    if st.st_size > _RETRIEVAL_MAX_FILE_BYTES:
                        _WORKSPACE_CANDIDATE_CACHE.put(
                            cache_key,
                            _CachedFileEntry(
                                stat_sig=stat_sig,
                                rejected=True,
                                reject_reason="oversized",
                            ),
                        )
                        continue
                    raw_bytes = Path(p_str).read_bytes()
                    if (
                        b"\x00" in raw_bytes
                        or len(raw_bytes) > _RETRIEVAL_MAX_FILE_BYTES
                    ):
                        reason = "binary" if b"\x00" in raw_bytes else "oversized"
                        _WORKSPACE_CANDIDATE_CACHE.put(
                            cache_key,
                            _CachedFileEntry(
                                stat_sig=stat_sig, rejected=True, reject_reason=reason
                            ),
                        )
                        continue
                    text = raw_bytes.decode("utf-8", errors="replace")
                    if ingest.scan_secret_content(text, file_path=rel_str) is not None:
                        _WORKSPACE_CANDIDATE_CACHE.put(
                            cache_key,
                            _CachedFileEntry(
                                stat_sig=stat_sig, rejected=True, reject_reason="secret"
                            ),
                        )
                        continue
                    symbols = tuple(_SYMBOL_DEF_RE.findall(text[:8000])[:24])
                    imports_list: List[str] = []
                    for im in _IMPORT_REF_RE.findall(text[:4000]):
                        for grp in im:
                            if grp:
                                imports_list.extend(
                                    part.strip().split(".")[-1].lower()
                                    for part in grp.split(",")
                                    if part.strip()
                                )
                    entry = _CachedFileEntry(
                        stat_sig=stat_sig,
                        rejected=False,
                        rel=rel_str,
                        rel_low=rel_str.lower(),
                        stem=stem_raw.lower(),
                        ext=ext_low,
                        text_len=len(text),
                        head_low=text[:1500].lower(),
                        snippet_2800=text[:2800],
                        symbols=symbols,
                        sym_low=" ".join(s.lower() for s in symbols),
                        imports=tuple(dict.fromkeys(imports_list)),
                    )
                    _WORKSPACE_CANDIDATE_CACHE.put(cache_key, entry)

                if entry.rejected:
                    continue

                cand_rel = entry.rel if entry.rel == rel_str else rel_str
                cand_rel_low = (
                    entry.rel_low if entry.rel == rel_str else rel_str.lower()
                )
                candidates.append(
                    {
                        "rel": cand_rel,
                        "rel_low": cand_rel_low,
                        "stem": entry.stem,
                        "ext": entry.ext,
                        "text_len": entry.text_len,
                        "head_low": entry.head_low,
                        "snippet_2800": entry.snippet_2800,
                        "symbols": entry.symbols,
                        "sym_low": entry.sym_low,
                        "imports": entry.imports,
                        "score": 0.0,
                    }
                )
            except Exception:
                continue
            if len(candidates) >= 120:
                break
        if len(candidates) >= 120:
            break

    if not candidates:
        return ""

    q_tokens = {
        tok.lower()
        for tok in re.findall(r"[a-zA-Z0-9_]{2,}", query or "")
        if tok.lower()
        not in {
            "the",
            "and",
            "for",
            "with",
            "this",
            "that",
            "from",
            "into",
            "please",
            "build",
            "make",
        }
    }

    # Pass 2 & 3 (EVALUATE -> REFINE up to max_cycles): score relevance and follow local imports
    target_tokens = set(q_tokens)
    for _cycle in range(max(1, min(3, int(max_cycles)))):
        discovered_refs: set[str] = set()
        for cand in candidates:
            if not target_tokens:
                # Default ranking favors key entrypoints & lean config files
                cand["score"] = (
                    1.0
                    if cand["stem"]
                    in ("main", "app", "index", "server", "cli", "readme")
                    else 0.4
                )
                continue
            rel_low = cand["rel_low"]
            sym_low = cand["sym_low"]
            head_low = cand["head_low"]
            score = 0.0
            for t in target_tokens:
                if t in cand["stem"] or t in rel_low:
                    score += 0.45
                elif t in sym_low:
                    score += 0.35
                elif t in head_low:
                    score += 0.15
            cand["score"] = round(min(1.5, score), 3)
            if cand["score"] >= 0.45:
                discovered_refs.update(cand["imports"][:8])
        if not discovered_refs or discovered_refs.issubset(target_tokens):
            break
        target_tokens.update(discovered_refs)

    candidates.sort(key=lambda c: (-float(c["score"]), c["text_len"], c["rel"]))

    # Pass 4 (PACK): Budgeted progressive snippet assembly (highest-signal files first)
    snippets: List[str] = []
    used = 0
    per_file_cap = 2800 if len(candidates) <= 6 else 2200
    for cand in candidates:
        snippet_text = cand["snippet_2800"][:per_file_cap]
        header = cand["rel"] + (
            f" (symbols: {', '.join(cand['symbols'][:6])})" if cand["symbols"] else ""
        )
        wrapped = ingest.wrap_untrusted_envelope(snippet_text, header=header)
        if used + len(wrapped) + 2 > max_chars:
            continue
        snippets.append(wrapped)
        used += len(wrapped) + 2
        if used >= max_chars * 0.94:
            break

    return "\n\n".join(snippets)


_TOOL_CALL_RE = re.compile(
    r"<tool_call>\s*(\{[\s\S]*?\})\s*</tool_call>", re.IGNORECASE
)
_META_TOOL_PROTOCOL = """<mcp_meta_tool_protocol>
You have Progressive Tool Discovery meta-tools connected via HUGUR's MCP Hub.
When you need live external data or tool actions, emit EXACTLY ONE XML block and wait for its <tool_result>:
<tool_call>{"tool": "pai_search_tools", "args": {"query": "github issues"}}</tool_call>
Available meta-tools:
1. pai_search_tools(query, server?) -> Find relevant MCP tool names without loading giant schemas.
2. pai_describe_tool(server, tool_name) -> Fetch full JSON inputSchema for one tool.
3. pai_call_tool(server, tool_name, arguments) -> Execute a tool through HUGUR's ToolBroker firewall.
4. pai_read_resource(server, uri) -> Read an MCP URI resource cleanly inside <untrusted_content>.
Once you have enough evidence, reply directly to the user WITHOUT emitting <tool_call>.
</mcp_meta_tool_protocol>"""


@dataclass
class PendingHITLToolAction:
    server: str
    tool: str
    arguments: Dict[str, Any]
    risk: str
    tainted: bool
    reason: str


@dataclass
class ToolLoopOutcome:
    final_reply: str
    tool_trace: List[Dict[str, Any]] = field(default_factory=list)
    context_tainted: bool = False
    pending_hitl: Optional[PendingHITLToolAction] = None
    turns_used: int = 0


class AgentToolLoop:
    """Progressive Discovery + Safe ReAct Loop integrating MCPHubManager & CRASHTracker."""

    def __init__(
        self,
        hub: mcp_hub.MCPHubManager,
        llm_fn: Callable[[str, str], Tuple[bool, str]],
        max_turns: int = 5,
        crash: Optional[crash_reasoning_mcp.CRASHTracker] = None,
    ) -> None:
        self.hub = hub
        self.llm_fn = llm_fn
        self.max_turns = max(1, min(10, int(max_turns)))
        self.crash = crash

    @staticmethod
    def parse_tool_call(raw_output: str) -> Optional[Dict[str, Any]]:
        m = _TOOL_CALL_RE.search(raw_output or "")
        if not m:
            return None
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict) and obj.get("tool"):
                return obj
        except json.JSONDecodeError:
            return None
        return None

    def run(
        self,
        system_prompt: str,
        user_prompt: str,
        initial_tainted: bool = False,
        confirm_fn: Optional[Callable[[ToolRequest], bool]] = None,
    ) -> ToolLoopOutcome:
        """Runs bounded multi-turn discovery + tool execution when live MCP servers exist."""
        live_clients = self.hub.get_live_clients()
        if not live_clients:
            ok, reply = self.llm_fn(system_prompt, user_prompt)
            return ToolLoopOutcome(
                final_reply=reply if ok else "",
                context_tainted=initial_tainted,
                turns_used=1,
            )

        tainted = bool(initial_tainted)
        trace: List[Dict[str, Any]] = []
        scratch: List[str] = []
        augmented_sys = f"{system_prompt}\n\n{_META_TOOL_PROTOCOL}"

        last_reply = ""
        for turn_idx in range(1, self.max_turns + 1):
            turn_user = user_prompt
            if scratch:
                turn_user = (
                    f"{user_prompt}\n\n<tool_execution_history>\n"
                    + "\n".join(scratch[-6:])
                    + "\n</tool_execution_history>"
                )

            ok, raw = self.llm_fn(augmented_sys, turn_user)
            if not ok:
                break
            last_reply = raw

            call_obj = self.parse_tool_call(raw)
            if not call_obj:
                clean = _TOOL_CALL_RE.sub("", raw).strip()
                return ToolLoopOutcome(
                    final_reply=clean,
                    tool_trace=trace,
                    context_tainted=tainted,
                    turns_used=turn_idx,
                )

            meta_name = str(call_obj.get("tool", "")).strip()
            args = (
                call_obj.get("args") if isinstance(call_obj.get("args"), dict) else {}
            )
            t0 = time.perf_counter()

            if meta_name == "pai_search_tools":
                res_list = self.hub.tool_index.search_tools(
                    query=str(args.get("query", "")),
                    server=args.get("server"),
                )
                obs = json.dumps(res_list, ensure_ascii=False)[:1800]
                trace.append(
                    {
                        "turn": turn_idx,
                        "tool": meta_name,
                        "args": args,
                        "ok": True,
                        "ms": round((time.perf_counter() - t0) * 1000, 1),
                    }
                )
                scratch.append(f'<tool_result tool="{meta_name}">{obs}</tool_result>')
            elif meta_name == "pai_describe_tool":
                srv = str(args.get("server", ""))
                tname = str(args.get("tool_name") or args.get("tool") or "")
                schema = self.hub.tool_index.describe_tool(srv, tname)
                obs = (
                    json.dumps(schema, ensure_ascii=False)[:2200]
                    if schema
                    else f"Tool '{srv}:{tname}' not found."
                )
                trace.append(
                    {
                        "turn": turn_idx,
                        "tool": f"{srv}:{tname}",
                        "args": args,
                        "ok": bool(schema),
                        "ms": round((time.perf_counter() - t0) * 1000, 1),
                    }
                )
                scratch.append(f'<tool_result tool="{meta_name}">{obs}</tool_result>')
            elif meta_name == "pai_read_resource":
                srv = str(args.get("server", ""))
                uri = str(args.get("uri", ""))
                client = live_clients.get(srv)
                if not client:
                    obs = f"Error: MCP server '{srv}' not connected."
                    trace.append(
                        {
                            "turn": turn_idx,
                            "tool": meta_name,
                            "args": args,
                            "ok": False,
                            "ms": 0.0,
                        }
                    )
                else:
                    try:
                        wrapped_res, redacted = client.read_resource(uri)
                        tainted = True
                        obs = wrapped_res[:2400]
                        trace.append(
                            {
                                "turn": turn_idx,
                                "tool": f"{srv}:resource",
                                "args": {"uri": uri, "redacted": redacted},
                                "ok": True,
                                "ms": round((time.perf_counter() - t0) * 1000, 1),
                            }
                        )
                    except Exception as exc:
                        obs = f"Resource error: {exc}"
                        trace.append(
                            {
                                "turn": turn_idx,
                                "tool": meta_name,
                                "args": args,
                                "ok": False,
                                "ms": 0.0,
                            }
                        )
                scratch.append(f'<tool_result tool="{meta_name}">{obs}</tool_result>')
            elif meta_name == "pai_call_tool":
                srv = str(args.get("server", ""))
                tname = str(args.get("tool_name") or args.get("tool") or "")
                targs = (
                    args.get("arguments")
                    if isinstance(args.get("arguments"), dict)
                    else {}
                )
                try:
                    t_res = self.hub.execute_tool(
                        server=srv,
                        tool_name=tname,
                        arguments=targs,
                        tainted=tainted,
                        confirm=confirm_fn,
                    )
                    tainted = tainted or t_res.tainted
                    obs = (t_res.sanitized_text or t_res.raw_text)[:2400]
                    trace.append(
                        {
                            "turn": turn_idx,
                            "tool": f"{srv}:{tname}",
                            "args": targs,
                            "ok": not t_res.is_error,
                            "redacted": t_res.secret_redacted,
                            "ms": round((time.perf_counter() - t0) * 1000, 1),
                        }
                    )
                    scratch.append(
                        f'<tool_result tool="{srv}:{tname}">{obs}</tool_result>'
                    )
                except Exception as exc:
                    if (
                        isinstance(exc, PermissionDenied)
                        or type(exc).__name__ == "PermissionDenied"
                    ):
                        trace.append(
                            {
                                "turn": turn_idx,
                                "tool": f"{srv}:{tname}",
                                "args": targs,
                                "ok": False,
                                "hitl_required": True,
                                "error": str(exc),
                            }
                        )
                        return ToolLoopOutcome(
                            final_reply=_TOOL_CALL_RE.sub("", raw).strip()
                            or f"Action `{srv}:{tname}` paused for user confirmation.",
                            tool_trace=trace,
                            context_tainted=tainted,
                            pending_hitl=PendingHITLToolAction(
                                server=srv,
                                tool=tname,
                                arguments=targs,
                                risk="WRITE_OR_DESTRUCTIVE",
                                tainted=tainted,
                                reason=str(exc),
                            ),
                            turns_used=turn_idx,
                        )
                    obs = f"Tool error: {exc}"
                    trace.append(
                        {
                            "turn": turn_idx,
                            "tool": f"{srv}:{tname}",
                            "args": targs,
                            "ok": False,
                            "error": str(exc),
                        }
                    )
                    scratch.append(
                        f'<tool_result tool="{srv}:{tname}">{obs}</tool_result>'
                    )
            else:
                scratch.append(
                    f'<tool_result tool="{meta_name}">Unknown meta-tool. Use pai_search_tools, pai_describe_tool, or pai_call_tool.</tool_result>'
                )

            if self.crash is not None:
                self.crash.record_step(
                    purpose="verification",
                    context=f"MCP tool turn {turn_idx}: {meta_name}",
                    thought=f"Invoked {meta_name} with args {json.dumps(args)[:200]}",
                    outcome=scratch[-1][:300] if scratch else "",
                    confidence=0.75 if trace and trace[-1].get("ok") else 0.45,
                )

        # Max turns reached: request crisp final synthesis without further tool calls
        synth_user = (
            f"{user_prompt}\n\n<tool_execution_history>\n"
            + "\n".join(scratch[-6:])
            + "\n</tool_execution_history>\nSynthesize your final response now with NO further tool_call tags."
        )
        ok_fin, fin_reply = self.llm_fn(system_prompt, synth_user)
        final_out = fin_reply if ok_fin else _TOOL_CALL_RE.sub("", last_reply).strip()
        return ToolLoopOutcome(
            final_reply=final_out,
            tool_trace=trace,
            context_tainted=tainted,
            turns_used=self.max_turns,
        )
