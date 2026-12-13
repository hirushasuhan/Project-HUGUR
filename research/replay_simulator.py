"""Side-Effect-Free Replay Simulator for HUGUR Evaluation Runs.

Adapted directly from `overmind-core/overmind` (`overbae/innermind/replay.py`):
- 3-tier deterministic tool matching: exact `(name, args)` -> idempotent read-only reuse ->
  fuzzy argument subset / first-unused same-name call.
- Dynamic turn ceiling `resolve_max_steps(recorded_tool_calls)` = `ceil(N * 1.5) + 5` (min 12, max 100).
- Finish-reason integrity checking (`length`, `max_tokens`, `max_output_tokens` mark `incomplete=True`).
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set

_DEFAULT_MAX_STEPS = 12
_MAX_STEPS_CEILING = 100
_STEP_HEADROOM = 1.5
_STEP_SLACK = 5
INCOMPLETE_FINISH_REASONS = frozenset({"length", "max_tokens", "max_output_tokens"})

_MUTATING_VERB_PREFIXES = (
    "write",
    "edit",
    "save",
    "create",
    "delete",
    "remove",
    "unlink",
    "rmdir",
    "exec",
    "run",
    "shell",
    "powershell",
    "click",
    "type",
    "press",
    "post",
    "put",
    "patch",
    "commit",
    "push",
    "merge",
    "deploy",
    "install",
    "activate",
    "pull",
)


def sanitize_tool_name(name: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]", "_", (name or "").strip())
    return clean[:64] or "tool"


def is_state_changing_tool(tool_name: str) -> bool:
    """Distinguishes read-only queries (re-usable during replay) from state-changing actions."""
    low = (tool_name or "").strip().lower()
    if not low:
        return True
    parts = re.split(r"[._/\-]+", low)
    return any(p.startswith(_MUTATING_VERB_PREFIXES) for p in parts if p)


def resolve_max_steps(
    *, recorded_tool_calls: int = 0, override: Optional[int] = None
) -> int:
    if override is not None:
        try:
            ov = int(override)
            if ov > 0:
                return min(ov, _MAX_STEPS_CEILING)
        except (TypeError, ValueError):
            pass
    if recorded_tool_calls <= 0:
        return _DEFAULT_MAX_STEPS
    derived = math.ceil(recorded_tool_calls * _STEP_HEADROOM) + _STEP_SLACK
    return max(_DEFAULT_MAX_STEPS, min(derived, _MAX_STEPS_CEILING))


def _args_equal(a: Any, b: Any) -> bool:
    return json.dumps(a or {}, sort_keys=True, default=str) == json.dumps(
        b or {}, sort_keys=True, default=str
    )


def _args_subset(cand: Any, recorded: Any) -> bool:
    if not isinstance(cand, dict) or not isinstance(recorded, dict) or not cand:
        return False
    return all(k in recorded and _args_equal(cand[k], recorded[k]) for k in cand)


@dataclass
class ToolResult:
    content: str
    error: str = ""
    matched: bool = True
    match_tier: str = (
        "exact"  # exact | idempotent_read | fuzzy_subset | fuzzy_name | miss
    )


@dataclass
class ReplayToolProvider:
    """Replays tool outputs from recorded traces without executing side effects on host/network."""

    recorded_calls: List[Dict[str, Any]] = field(default_factory=list)
    tool_defs: List[Dict[str, Any]] = field(default_factory=list)
    _used: Set[int] = field(default_factory=set)
    exact_hits: int = 0
    idempotent_hits: int = 0
    fuzzy_hits: int = 0
    misses: int = 0

    @classmethod
    def from_trace_spans(
        cls,
        spans: List[Dict[str, Any]],
        tool_defs: Optional[List[Dict[str, Any]]] = None,
    ) -> "ReplayToolProvider":
        recorded: List[Dict[str, Any]] = []
        for sp in spans:
            if not isinstance(sp, dict):
                continue
            tname = str(sp.get("tool_name") or "").strip()
            if not tname or sp.get("span_type") not in (
                "tool",
                "retrieval",
                "desktop_action",
            ):
                continue
            recorded.append(
                {
                    "name": sanitize_tool_name(tname),
                    "original_name": tname,
                    "arguments": sp.get("tool_args")
                    if isinstance(sp.get("tool_args"), dict)
                    else {},
                    "result": sp.get("tool_result") or sp.get("output_redacted") or "",
                    "error": "tool error" if sp.get("status") == "error" else "",
                }
            )
        return cls(recorded_calls=recorded, tool_defs=tool_defs or [])

    def original_name(self, advertised: str) -> str:
        for t in self.tool_defs:
            raw = str(t.get("name") or "")
            if sanitize_tool_name(raw) == advertised:
                return raw
        for rec in self.recorded_calls:
            if rec.get("name") == advertised and rec.get("original_name"):
                return str(rec["original_name"])
        return advertised

    @staticmethod
    def _name_matches(rec: Dict[str, Any], name: str) -> bool:
        if name in (rec.get("name"), rec.get("original_name")):
            return True
        return (
            sanitize_tool_name(str(rec.get("original_name") or rec.get("name") or ""))
            == name
        )

    def execute(
        self, name: str, arguments: Optional[Dict[str, Any]] = None
    ) -> ToolResult:
        args = arguments if isinstance(arguments, dict) else {}

        # Tier 1: exact unused (name + arguments)
        for i, rec in enumerate(self.recorded_calls):
            if (
                i not in self._used
                and self._name_matches(rec, name)
                and _args_equal(rec.get("arguments"), args)
            ):
                self._used.add(i)
                self.exact_hits += 1
                return self._serve(i, "exact")

        # Tier 2: already-consumed read-only identical call (idempotent read reuse)
        if not is_state_changing_tool(self.original_name(name)):
            for i, rec in enumerate(self.recorded_calls):
                if (
                    i in self._used
                    and self._name_matches(rec, name)
                    and _args_equal(rec.get("arguments"), args)
                ):
                    self.idempotent_hits += 1
                    return self._serve(i, "idempotent_read")

        # Tier 3a: fuzzy subset of recorded args
        for i, rec in enumerate(self.recorded_calls):
            if (
                i not in self._used
                and self._name_matches(rec, name)
                and _args_subset(args, rec.get("arguments"))
            ):
                self._used.add(i)
                self.fuzzy_hits += 1
                return self._serve(i, "fuzzy_subset")

        # Tier 3b: first unused call with matching tool name
        for i, rec in enumerate(self.recorded_calls):
            if i not in self._used and self._name_matches(rec, name):
                self._used.add(i)
                self.fuzzy_hits += 1
                return self._serve(i, "fuzzy_name")

        self.misses += 1
        return ToolResult(
            content="",
            error=f"No recorded result for tool '{name}'",
            matched=False,
            match_tier="miss",
        )

    def _serve(self, idx: int, tier: str) -> ToolResult:
        rec = self.recorded_calls[idx]
        raw = rec.get("result")
        content = raw if isinstance(raw, str) else json.dumps(raw, default=str)
        return ToolResult(
            content=content,
            error=str(rec.get("error") or ""),
            matched=True,
            match_tier=tier,
        )


def run_replay_episode(
    *,
    prompt: str,
    spans: List[Dict[str, Any]],
    step_fn: Callable[[List[Dict[str, Any]], List[Dict[str, Any]]], Dict[str, Any]],
    system_prompt: str = "",
    tool_defs: Optional[List[Dict[str, Any]]] = None,
    max_steps_override: Optional[int] = None,
) -> Dict[str, Any]:
    """Runs one model evaluation episode against a `ReplayToolProvider` cleanly."""
    provider = ReplayToolProvider.from_trace_spans(spans, tool_defs=tool_defs)
    max_steps = resolve_max_steps(
        recorded_tool_calls=len(provider.recorded_calls), override=max_steps_override
    )
    messages: List[Dict[str, Any]] = []
    if system_prompt.strip():
        messages.append({"role": "system", "content": system_prompt.strip()})
    messages.append({"role": "user", "content": prompt})

    called_tools: List[str] = []
    final_output = ""
    finish_reason = "stop"
    incomplete = False

    for step_idx in range(max_steps):
        turn = step_fn(messages, provider.tool_defs) or {}
        finish_reason = str(turn.get("finish_reason") or "stop")
        if finish_reason in INCOMPLETE_FINISH_REASONS:
            incomplete = True
        tool_calls = turn.get("tool_calls") or []
        content = str(turn.get("content") or "")
        if not tool_calls:
            final_output = content
            break

        messages.append(
            {"role": "assistant", "content": content, "tool_calls": tool_calls}
        )
        for tc in tool_calls:
            tname = str(tc.get("name") or "")
            targs = tc.get("arguments") if isinstance(tc.get("arguments"), dict) else {}
            called_tools.append(provider.original_name(tname))
            res = provider.execute(tname, targs)
            messages.append(
                {
                    "role": "tool",
                    "name": tname,
                    "content": res.content
                    if not res.error
                    else f"ERROR: {res.error}\n{res.content}".strip(),
                }
            )
    else:
        incomplete = True

    return {
        "final_output": final_output,
        "called_tools": called_tools,
        "steps_used": len(called_tools) + 1,
        "max_steps": max_steps,
        "finish_reason": finish_reason,
        "incomplete": incomplete,
        "replay_stats": {
            "exact_hits": provider.exact_hits,
            "idempotent_hits": provider.idempotent_hits,
            "fuzzy_hits": provider.fuzzy_hits,
            "misses": provider.misses,
        },
    }
