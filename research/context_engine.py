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
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from research import (
    crash_reasoning_mcp,
    ingest,
    mcp_hub,
    model_resource_manager,
    path_security,
    prompt_optimizer,
)
from research.capabilities import PermissionDenied, ToolRequest
from research.thinking_engine import ContextBudget


def estimate_tokens(text: str) -> int:
    """Fast cross-model token approximation (~4 UTF-8 chars per token)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


VALID_OVERFLOW_POLICIES: tuple[str, ...] = (
    "truncate_middle",
    "rolling_window",
    "stop_at_limit",
)


def normalize_overflow_policy(policy: str | None) -> str:
    """Normalize a context overflow policy string against the allowlist."""
    cleaned = str(policy or "").strip().lower()
    if cleaned in VALID_OVERFLOW_POLICIES:
        return cleaned
    return "truncate_middle"


@dataclass
class ContextTelemetry:
    num_ctx: int
    tier: str
    total_tokens_est: int
    utilization_pct: float
    compacted_turns: int
    sections: dict[str, int] = field(default_factory=dict)
    context_mode: str = "chat"
    kv_prefix_chars: int = 0
    saved_tokens_est: int = 0
    ccr_refs: list[str] = field(default_factory=list)
    topic_decision: str = "same_topic"
    topic_id: str = "main"
    workspace_attached: bool = False
    overflow_policy: str = "truncate_middle"
    context_length_exceeded: bool = False
    dropped_turns: int = 0
    stages_applied: list[str] = field(default_factory=list)
    available_input_tokens: int = 0
    reserved_output_tokens: int = 0
    context_headroom_tokens: int = model_resource_manager.CONTEXT_HEADROOM

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ContextWindowAssembler:
    """Packs prompt layers into `ContextBudget.num_ctx` with Observation Masking, Strategic Compaction & KV stability."""

    @staticmethod
    def _compact_history_with_policy(
        history_turns: list[dict[str, str]],
        max_chars: int = 5600,
        recent_full_turns: int = 4,
        bulky_threshold: int = 1100,
        overflow_policy: str = "truncate_middle",
    ) -> tuple[str, int, int]:
        """Policy-aware history trimmer returning (rendered_text, compacted_turns, dropped_turns)."""
        if not history_turns:
            return "", 0, 0

        policy = normalize_overflow_policy(overflow_policy)
        total = len(history_turns)

        if policy == "stop_at_limit":
            verbatim_lines = [
                f"{str(turn.get('role', 'user')).capitalize()}: {str(turn.get('content', '')).strip()}"
                for turn in history_turns
            ]
            return "\n".join(verbatim_lines), 0, 0

        if policy == "rolling_window":
            # Drop oldest turns first while keeping recent exchanges verbatim.
            formatted = [
                f"{str(turn.get('role', 'user')).capitalize()}: {str(turn.get('content', '')).strip()}"
                for turn in history_turns
            ]
            kept = list(formatted)
            dropped_count = 0
            marker = "... [earlier turns dropped to fit rolling window] ...\n"
            while len(kept) > 1:
                candidate = (marker if dropped_count > 0 else "") + "\n".join(kept)
                if len(candidate) <= max_chars:
                    break
                kept.pop(0)
                dropped_count += 1
            joined = (marker if dropped_count > 0 else "") + "\n".join(kept)
            if len(joined) > max_chars:
                keep_tail = max(120, max_chars - len(marker))
                joined = marker + joined[-keep_tail:]
                if dropped_count == 0:
                    dropped_count = 1
            return joined, 0, dropped_count

        # Default policy: truncate_middle — preserve first user message + newest turns; compact/drop middle.
        compacted_count = 0
        dropped_count = 0
        first_user_idx = next(
            (
                i
                for i, t in enumerate(history_turns)
                if str(t.get("role", "")).strip().lower() == "user"
            ),
            0,
        )
        use_phase_summary = total >= 5
        recent_cutoff = max(0, total - max(2, recent_full_turns))
        mask_cutoff = max(0, total - min(2, recent_full_turns))

        anchor_line = ""
        older_summaries: list[str] = []
        rendered_recent: list[str] = []

        for idx, turn in enumerate(history_turns):
            role = str(turn.get("role", "user")).capitalize()
            content = str(turn.get("content", "")).strip()
            if idx == first_user_idx and idx < recent_cutoff:
                anchor_line = f"{role}: {content}"
                continue
            is_older = idx < recent_cutoff
            if use_phase_summary and is_older:
                snippet = re.sub(r"\s+", " ", content)[:240].strip()
                if snippet:
                    older_summaries.append(f"- {role}: {snippet}")
                compacted_count += 1
                continue
            if (
                idx != first_user_idx
                and idx < mask_cutoff
                and len(content) > bulky_threshold
            ):
                content, _meta = prompt_optimizer.smart_crush_text(
                    content,
                    max_chars=max(560, bulky_threshold),
                    label=f"turn_{idx}",
                )
                compacted_count += 1
            rendered_recent.append(f"{role}: {content}")

        def _join_middle(
            anchor: str, summaries: list[str], recent: list[str], had_drop: bool
        ) -> str:
            parts_out: list[str] = []
            if anchor:
                parts_out.append(anchor)
            if summaries:
                summary_block = (
                    "<compacted_phase_summary>\n"
                    + "\n".join(summaries[-14:])
                    + "\n</compacted_phase_summary>"
                )
                parts_out.append(summary_block)
            elif had_drop:
                parts_out.append(
                    "... [middle turns truncated to fit context budget] ..."
                )
            if recent:
                parts_out.append("\n".join(recent))
            return "\n\n".join(parts_out)

        if len(older_summaries) > 14:
            dropped_count += len(older_summaries) - 14
            older_summaries = older_summaries[-14:]

        joined = _join_middle(
            anchor_line, older_summaries, rendered_recent, dropped_count > 0
        )

        # If still over budget, drop middle summary lines first, then oldest recent turns (never dropping anchor or newest turn)
        while len(joined) > max_chars and older_summaries:
            older_summaries.pop(0)
            dropped_count += 1
            joined = _join_middle(anchor_line, older_summaries, rendered_recent, True)

        while len(joined) > max_chars and len(rendered_recent) > 1:
            # Keep first_user_idx if it landed inside rendered_recent
            if not anchor_line and len(rendered_recent) > 2:
                rendered_recent.pop(1)
            else:
                rendered_recent.pop(0)
            dropped_count += 1
            joined = _join_middle(anchor_line, older_summaries, rendered_recent, True)

        if len(joined) > max_chars:
            marker = "\n... [middle turns truncated to fit context budget] ...\n"
            avail = max(160, max_chars - len(marker))
            if anchor_line:
                head_budget = min(len(anchor_line), max(80, avail // 2))
                tail_budget = max(80, avail - head_budget)
                tail_src = "\n".join(rendered_recent) if rendered_recent else joined
                joined = anchor_line[:head_budget] + marker + tail_src[-tail_budget:]
            else:
                head_budget = avail // 3
                tail_budget = avail - head_budget
                joined = joined[:head_budget] + marker + joined[-tail_budget:]
            if dropped_count == 0:
                dropped_count = 1

        return joined, compacted_count, dropped_count

    @staticmethod
    def compact_history_with_observation_masking(
        history_turns: list[dict[str, str]],
        max_chars: int = 5600,
        recent_full_turns: int = 4,
        bulky_threshold: int = 1100,
        overflow_policy: str = "truncate_middle",
    ) -> tuple[str, int]:
        """Compacts older verbose tool/code outputs and summarizes prior phases when turns grow long."""
        joined, compacted_count, _dropped_count = (
            ContextWindowAssembler._compact_history_with_policy(
                history_turns=history_turns,
                max_chars=max_chars,
                recent_full_turns=recent_full_turns,
                bulky_threshold=bulky_threshold,
                overflow_policy=overflow_policy,
            )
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
        history_turns: list[dict[str, str]] | None = None,
        budget_shares: dict[str, float] | None = None,
        context_mode: str = "chat",
        topic_decision: str = "same_topic",
        topic_id: str = "main",
        overflow_policy: str = "truncate_middle",
    ) -> tuple[str, ContextTelemetry]:
        """Assembles prompt sections strictly bounded within `budget.num_ctx` tokens."""
        policy = normalize_overflow_policy(overflow_policy)
        max_total_chars = max(
            4000, (budget.num_ctx - min(budget.max_tokens, budget.num_ctx // 3)) * 4
        )
        sys_str = cognitive_system_prompt.strip()
        usr_str = user_query.strip()
        remaining = max(1200, max_total_chars - len(sys_str) - len(usr_str) - 256)

        op_idx = sys_str.find("<operational_parameters>")
        kv_prefix_chars = op_idx if op_idx > 0 else len(sys_str)

        sections: dict[str, int] = {
            "system_core": estimate_tokens(sys_str),
            "user_query": estimate_tokens(usr_str),
        }
        shares = budget_shares or {}

        saved_tokens_est = 0
        ccr_refs: list[str] = []

        effective_history = (
            [] if topic_decision == "isolated_side_branch" else (history_turns or [])
        )
        # Reserve headroom for recent conversation history before RAG/tools consume the entire budget
        history_reserve = min(int(remaining * 0.35), 2400) if effective_history else 0
        allocatable = max(400, remaining - history_reserve)

        def _take(label: str, raw: str, share: float) -> str:
            nonlocal allocatable, saved_tokens_est
            clean = (raw or "").strip()
            if not clean:
                return ""
            if policy == "stop_at_limit":
                sections[label] = estimate_tokens(clean)
                return clean
            if allocatable <= 120:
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
        hist_text, compacted_turns, dropped_turns = cls._compact_history_with_policy(
            effective_history,
            max_chars=hist_budget_chars,
            overflow_policy=policy,
        )
        if hist_text:
            sections["history"] = estimate_tokens(hist_text)

        context_length_exceeded = False
        stages_applied: list[str] = []
        available_input_tokens = 0
        reserved_output_tokens = 0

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
                overflow_policy=policy,
            )
            c_sec = cascade["sections"]
            tool_blk = c_sec["mcp_tool_index"]
            res_blk = c_sec["attached_resources"]
            web_blk = c_sec["grounded_web"]
            proj_blk = c_sec["project_files"]
            hist_text = c_sec["history"]
            context_length_exceeded = bool(
                cascade.get("context_length_exceeded", False)
            )
            stages_applied = list(cascade.get("stages_applied") or [])
            available_input_tokens = int(cascade["available_input_tokens"])
            reserved_output_tokens = int(cascade["reserved_output_tokens"])
            if hist_text:
                sections["history"] = estimate_tokens(hist_text)
        elif policy == "stop_at_limit":
            deployed_ctx = max(1024, int(budget.num_ctx))
            reserve = max(
                256,
                min(
                    int(budget.max_tokens),
                    max(512, deployed_ctx // 3),
                    max(256, deployed_ctx // 2),
                ),
            )
            available_input = max(
                256,
                deployed_ctx - reserve - model_resource_manager.CONTEXT_HEADROOM,
            )
            available_input_tokens = available_input
            reserved_output_tokens = reserve
            raw_chars = sum(
                len(x)
                for x in (
                    sys_str,
                    tool_blk,
                    res_blk,
                    web_blk,
                    proj_blk,
                    hist_text,
                    extra_guidance.strip(),
                    usr_str,
                )
            )
            if estimate_tokens("x" * raw_chars) > available_input:
                context_length_exceeded = True
                stages_applied = [
                    "stage4_context_budget_exceeded",
                    "stop_at_limit_halt",
                ]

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
            overflow_policy=policy,
            context_length_exceeded=context_length_exceeded,
            dropped_turns=dropped_turns,
            stages_applied=stages_applied,
            available_input_tokens=available_input_tokens,
            reserved_output_tokens=reserved_output_tokens,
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

    stat_sig: tuple[int, int, int]  # (st_mtime_ns, st_size, st_ino)
    rejected: bool = False
    reject_reason: str = ""
    rel: str = ""
    rel_low: str = ""
    stem: str = ""
    ext: str = ""
    text_len: int = 0
    head_low: str = ""
    head_trigrams: frozenset[str] = frozenset()
    snippet_2800: str = ""
    symbols: tuple[str, ...] = ()
    sym_low: str = ""
    imports: tuple[str, ...] = ()


class _CandidateIndexCache:
    """Thread-safe bounded LRU cache keyed by normalized file path and validated by os.lstat."""

    def __init__(self, max_entries: int = _RETRIEVAL_CACHE_MAX_ENTRIES) -> None:
        self._max_entries = max(1, int(max_entries))
        self._lock = threading.RLock()
        self._entries: OrderedDict[str, _CachedFileEntry] = OrderedDict()

    def get(self, key: str, stat_sig: tuple[int, int, int]) -> _CachedFileEntry | None:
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

_RETRIEVAL_TREE_CACHE_MAX_ENTRIES = 64
_RETRIEVAL_DENIED_FILENAMES = frozenset(
    {".env", "cloud_ai.json", "credentials.json", "tokens.json"}
)


_stat_is_symlink_or_reparse = path_security.stat_is_symlink_or_reparse


@dataclass(frozen=True, slots=True)
class _SnapshotCandidateRef:
    path_str: str
    cache_key: str
    rel_str: str
    stem_low: str
    ext_low: str


@dataclass(frozen=True, slots=True)
class _WorkspaceTreeSnapshot:
    dir_sigs: tuple[tuple[str, tuple[int, int, int, int]], ...]
    candidate_refs: tuple[_SnapshotCandidateRef, ...]
    truncated: bool


class _WorkspaceTreeCache:
    """Thread-safe bounded LRU cache for workspace directory traversal snapshots."""

    def __init__(self, max_entries: int = _RETRIEVAL_TREE_CACHE_MAX_ENTRIES) -> None:
        self._max_entries = max(1, int(max_entries))
        self._lock = threading.RLock()
        self._entries: OrderedDict[str, _WorkspaceTreeSnapshot] = OrderedDict()

    def get(self, key: str) -> _WorkspaceTreeSnapshot | None:
        with self._lock:
            snap = self._entries.get(key)
            if snap is None:
                return None
            self._entries.move_to_end(key)
            return snap

    def put(self, key: str, snapshot: _WorkspaceTreeSnapshot) -> None:
        with self._lock:
            self._entries[key] = snapshot
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def invalidate(self, key: str) -> None:
        with self._lock:
            self._entries.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


_WORKSPACE_TREE_CACHE = _WorkspaceTreeCache(
    max_entries=_RETRIEVAL_TREE_CACHE_MAX_ENTRIES
)


def clear_workspace_context_cache() -> None:
    """Clears both the workspace retrieval candidate index cache and tree snapshot cache."""
    _WORKSPACE_CANDIDATE_CACHE.clear()
    _WORKSPACE_TREE_CACHE.clear()


def _is_tree_snapshot_valid(snapshot: _WorkspaceTreeSnapshot) -> bool:
    """Validates all visited directory lstat signatures in a cached workspace tree snapshot."""
    for dir_path, expected_sig in snapshot.dir_sigs:
        try:
            st = os.lstat(dir_path)
        except OSError:
            return False
        if _stat_is_symlink_or_reparse(st) or not stat.S_ISDIR(st.st_mode):
            return False
        if (st.st_mode, st.st_mtime_ns, st.st_size, st.st_ino) != expected_sig:
            return False
    return True


def _load_or_cache_candidate_entry(
    p_str: str,
    cache_key: str,
    rel_str: str,
    stem_low: str,
    ext_low: str,
    st: os.stat_result,
) -> _CachedFileEntry:
    stat_sig = (st.st_mtime_ns, st.st_size, st.st_ino)
    entry = _WORKSPACE_CANDIDATE_CACHE.get(cache_key, stat_sig)
    if entry is not None:
        return entry

    if st.st_size > _RETRIEVAL_MAX_FILE_BYTES:
        entry = _CachedFileEntry(
            stat_sig=stat_sig,
            rejected=True,
            reject_reason="oversized",
        )
        _WORKSPACE_CANDIDATE_CACHE.put(cache_key, entry)
        return entry

    raw_bytes = Path(p_str).read_bytes()
    if b"\x00" in raw_bytes or len(raw_bytes) > _RETRIEVAL_MAX_FILE_BYTES:
        reason = "binary" if b"\x00" in raw_bytes else "oversized"
        entry = _CachedFileEntry(stat_sig=stat_sig, rejected=True, reject_reason=reason)
        _WORKSPACE_CANDIDATE_CACHE.put(cache_key, entry)
        return entry

    text = raw_bytes.decode("utf-8", errors="replace")
    if ingest.scan_secret_content(text, file_path=rel_str) is not None:
        entry = _CachedFileEntry(
            stat_sig=stat_sig, rejected=True, reject_reason="secret"
        )
        _WORKSPACE_CANDIDATE_CACHE.put(cache_key, entry)
        return entry

    symbols = tuple(_SYMBOL_DEF_RE.findall(text[:8000])[:24])
    imports_list: list[str] = []
    for im in _IMPORT_REF_RE.findall(text[:4000]):
        for grp in im:
            if grp:
                imports_list.extend(
                    part.strip().split(".")[-1].lower()
                    for part in grp.split(",")
                    if part.strip()
                )
    head_low = text[:1500].lower()
    head_trigrams = (
        frozenset(head_low[i : i + 3] for i in range(len(head_low) - 2))
        if len(head_low) >= 3
        else frozenset()
    )
    entry = _CachedFileEntry(
        stat_sig=stat_sig,
        rejected=False,
        rel=rel_str,
        rel_low=rel_str.lower(),
        stem=stem_low,
        ext=ext_low,
        text_len=len(text),
        head_low=head_low,
        head_trigrams=head_trigrams,
        snippet_2800=text[:2800],
        symbols=symbols,
        sym_low=" ".join(s.lower() for s in symbols),
        imports=tuple(dict.fromkeys(imports_list)),
    )
    _WORKSPACE_CANDIDATE_CACHE.put(cache_key, entry)
    return entry


def _entry_to_candidate_dict(entry: _CachedFileEntry, rel_str: str) -> dict[str, Any]:
    cand_rel = entry.rel if entry.rel == rel_str else rel_str
    cand_rel_low = entry.rel_low if entry.rel == rel_str else rel_str.lower()
    return {
        "rel": cand_rel,
        "rel_low": cand_rel_low,
        "stem": entry.stem,
        "ext": entry.ext,
        "text_len": entry.text_len,
        "head_low": entry.head_low,
        "head_trigrams": entry.head_trigrams,
        "snippet_2800": entry.snippet_2800,
        "symbols": entry.symbols,
        "sym_low": entry.sym_low,
        "imports": entry.imports,
        "score": 0.0,
    }


def _scan_workspace_tree_scandir(
    folder_str: str,
) -> tuple[list[dict[str, Any]], _WorkspaceTreeSnapshot]:
    """Single-pass pre-order os.scandir traversal matching sorted os.walk order."""
    candidates: list[dict[str, Any]] = []
    dir_sigs: list[tuple[str, tuple[int, int, int, int]]] = []
    candidate_refs: list[_SnapshotCandidateRef] = []
    truncated = False

    # Stack holds (dir_path, rel_prefix) in reverse sorted order for pre-order DFS
    stack: list[tuple[str, str]] = [(folder_str, "")]
    while stack:
        root, rel_prefix = stack.pop()
        try:
            st_dir = os.lstat(root)
        except OSError:
            continue
        if _stat_is_symlink_or_reparse(st_dir) or not stat.S_ISDIR(st_dir.st_mode):
            continue
        dir_sigs.append(
            (root, (st_dir.st_mode, st_dir.st_mtime_ns, st_dir.st_size, st_dir.st_ino))
        )

        subdirs: list[tuple[str, str]] = []
        files: list[tuple[str, os.DirEntry[str]]] = []
        try:
            with os.scandir(root) as it:
                for de in it:
                    name = de.name
                    try:
                        est = de.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if _stat_is_symlink_or_reparse(est):
                        continue
                    if stat.S_ISDIR(est.st_mode):
                        if (
                            name.lower() not in _RETRIEVAL_EXCLUDED_DIRS
                            and not name.startswith(".")
                            and not ingest.is_junk_dir(name)
                        ):
                            subdirs.append((name, de.path))
                    elif stat.S_ISREG(est.st_mode):
                        files.append((name, de))
        except OSError:
            continue

        files.sort(key=lambda item: item[0])
        for fname, de in files:
            stem_raw, ext_raw = os.path.splitext(fname)
            ext_low = ext_raw.lower()
            if ext_low not in _RETRIEVAL_CODE_EXTS:
                continue
            p_str = de.path
            if fname.lower() in _RETRIEVAL_DENIED_FILENAMES or ingest.is_secret_file(
                p_str
            ):
                continue
            try:
                # Use os.lstat rather than de.stat(follow_symlinks=False): on Windows,
                # DirEntry.stat(follow_symlinks=False) reads WIN32_FIND_DATA with st_ino=0,
                # whereas warm-turn validation via os.lstat() returns the real NTFS file index.
                st = os.lstat(p_str)
                if _stat_is_symlink_or_reparse(st) or not stat.S_ISREG(st.st_mode):
                    continue
                cache_key = os.path.normcase(os.path.abspath(p_str))
                rel_str = rel_prefix + fname
                stem_low = stem_raw.lower()
                candidate_refs.append(
                    _SnapshotCandidateRef(
                        path_str=p_str,
                        cache_key=cache_key,
                        rel_str=rel_str,
                        stem_low=stem_low,
                        ext_low=ext_low,
                    )
                )
                entry = _load_or_cache_candidate_entry(
                    p_str, cache_key, rel_str, stem_low, ext_low, st
                )
                if entry.rejected:
                    continue
                candidates.append(_entry_to_candidate_dict(entry, rel_str))
            except Exception:
                continue
            if len(candidates) >= 120:
                truncated = True
                break

        if len(candidates) >= 120:
            break

        subdirs.sort(key=lambda item: item[0], reverse=True)
        for dname, dpath in subdirs:
            stack.append((dpath, f"{rel_prefix}{dname}/"))

    snapshot = _WorkspaceTreeSnapshot(
        dir_sigs=tuple(dir_sigs),
        candidate_refs=tuple(candidate_refs),
        truncated=truncated,
    )
    return candidates, snapshot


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
    folder_str = os.fspath(folder_path)
    try:
        st_root = os.lstat(folder_str)
    except OSError:
        return ""
    if _stat_is_symlink_or_reparse(st_root) or not stat.S_ISDIR(st_root.st_mode):
        return ""

    # Pass 1 (DISPATCH): Discover safe files + extract lightweight symbol indexes
    root_key = os.path.normcase(os.path.abspath(folder_str))
    candidates: list[dict[str, Any]] | None = None
    snapshot = _WORKSPACE_TREE_CACHE.get(root_key)
    if snapshot is not None and _is_tree_snapshot_valid(snapshot):
        warm_candidates: list[dict[str, Any]] = []
        snapshot_stale = False
        for ref in snapshot.candidate_refs:
            try:
                st = os.lstat(ref.path_str)
            except OSError:
                snapshot_stale = True
                break
            if _stat_is_symlink_or_reparse(st) or not stat.S_ISREG(st.st_mode):
                snapshot_stale = True
                break
            try:
                entry = _load_or_cache_candidate_entry(
                    ref.path_str,
                    ref.cache_key,
                    ref.rel_str,
                    ref.stem_low,
                    ref.ext_low,
                    st,
                )
            except Exception:
                continue
            if entry.rejected:
                continue
            warm_candidates.append(_entry_to_candidate_dict(entry, ref.rel_str))
            if len(warm_candidates) >= 120:
                break
        if not snapshot_stale and not (
            snapshot.truncated and len(warm_candidates) < 120
        ):
            candidates = warm_candidates
        else:
            _WORKSPACE_TREE_CACHE.invalidate(root_key)

    if candidates is None:
        candidates, new_snapshot = _scan_workspace_tree_scandir(folder_str)
        _WORKSPACE_TREE_CACHE.put(root_key, new_snapshot)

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
    if not q_tokens:
        for cand in candidates:
            # Default ranking favors key entrypoints & lean config files
            cand["score"] = (
                1.0
                if cand["stem"] in ("main", "app", "index", "server", "cli", "readme")
                else 0.4
            )
    else:
        target_tokens = set(q_tokens)
        delta_pairs: tuple[tuple[str, str], ...] = tuple(
            (t, t[:3] if len(t) >= 3 else "") for t in target_tokens
        )
        n_cands = len(candidates)
        raw_scores = [0] * n_cands
        imports_collected = [False] * n_cands
        max_iter = max(1, min(3, int(max_cycles)))
        for _cycle in range(max_iter):
            discovered_refs: set[str] = set()
            for idx_c, cand in enumerate(candidates):
                score_int = raw_scores[idx_c]
                if score_int < 150:
                    rel_low = cand["rel_low"]
                    sym_low = cand["sym_low"]
                    head_low = cand["head_low"]
                    head_tri = cand["head_trigrams"]
                    for t, tri in delta_pairs:
                        if t in rel_low:
                            score_int += 45
                        elif sym_low and t in sym_low:
                            score_int += 35
                        elif (not tri or tri in head_tri) and t in head_low:
                            score_int += 15
                        if score_int >= 150:
                            score_int = 150
                            break
                    raw_scores[idx_c] = score_int
                if score_int >= 45 and not imports_collected[idx_c]:
                    imports_collected[idx_c] = True
                    discovered_refs.update(cand["imports"][:8])
            new_refs = discovered_refs - target_tokens
            if not new_refs:
                break
            target_tokens.update(new_refs)
            delta_pairs = tuple((t, t[:3] if len(t) >= 3 else "") for t in new_refs)
        for cand, score_int in zip(candidates, raw_scores, strict=True):
            cand["score"] = score_int / 100.0

    candidates.sort(key=lambda c: (-float(c["score"]), c["text_len"], c["rel"]))

    # Pass 4 (PACK): Budgeted progressive snippet assembly (highest-signal files first)
    snippets: list[str] = []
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
    arguments: dict[str, Any]
    risk: str
    tainted: bool
    reason: str


@dataclass
class ToolLoopOutcome:
    final_reply: str
    tool_trace: list[dict[str, Any]] = field(default_factory=list)
    context_tainted: bool = False
    pending_hitl: PendingHITLToolAction | None = None
    turns_used: int = 0


class AgentToolLoop:
    """Progressive Discovery + Safe ReAct Loop integrating MCPHubManager & CRASHTracker."""

    def __init__(
        self,
        hub: mcp_hub.MCPHubManager,
        llm_fn: Callable[[str, str], tuple[bool, str]],
        max_turns: int = 5,
        crash: crash_reasoning_mcp.CRASHTracker | None = None,
        allowed_servers: Iterable[str] | None = None,
    ) -> None:
        self.hub = hub
        self.llm_fn = llm_fn
        self.max_turns = max(1, min(10, int(max_turns)))
        self.crash = crash
        self.allowed_servers: set[str] | None = (
            {str(s).strip() for s in allowed_servers if str(s).strip()}
            if allowed_servers is not None
            else None
        )

    @staticmethod
    def parse_tool_call(raw_output: str) -> dict[str, Any] | None:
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
        confirm_fn: Callable[[ToolRequest], bool] | None = None,
    ) -> ToolLoopOutcome:
        """Runs bounded multi-turn discovery + tool execution when live MCP servers exist."""
        live_clients = self.hub.get_live_clients()
        if self.allowed_servers is not None:
            live_clients = {
                name: client
                for name, client in live_clients.items()
                if name in self.allowed_servers
            }
        if not live_clients:
            ok, reply = self.llm_fn(system_prompt, user_prompt)
            return ToolLoopOutcome(
                final_reply=reply if ok else "",
                context_tainted=initial_tainted,
                turns_used=1,
            )

        tainted = bool(initial_tainted)
        trace: list[dict[str, Any]] = []
        scratch: list[str] = []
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
                req_srv = args.get("server")
                if (
                    self.allowed_servers is not None
                    and req_srv
                    and str(req_srv).strip() not in self.allowed_servers
                ):
                    res_list = []
                else:
                    res_list = self.hub.tool_index.search_tools(
                        query=str(args.get("query", "")),
                        server=req_srv,
                    )
                    if self.allowed_servers is not None:
                        res_list = [
                            item
                            for item in res_list
                            if isinstance(item, dict)
                            and str(item.get("server", "")).strip()
                            in self.allowed_servers
                        ]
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
                if self.allowed_servers is not None and srv not in self.allowed_servers:
                    schema = None
                    obs = f"Error: MCP server '{srv}' is not in the active preset allowlist."
                else:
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
                if self.allowed_servers is not None and srv not in self.allowed_servers:
                    obs = f"Error: MCP server '{srv}' is not permitted by the active assistant preset allowlist."
                    trace.append(
                        {
                            "turn": turn_idx,
                            "tool": f"{srv}:{tname}",
                            "args": targs,
                            "ok": False,
                            "error": obs,
                            "ms": 0.0,
                        }
                    )
                    scratch.append(
                        f'<tool_result tool="{srv}:{tname}">{obs}</tool_result>'
                    )
                    continue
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
