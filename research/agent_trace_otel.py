"""Local OTel-GenAI + Overmind Span & Trajectory Collector for HUGUR AI.

Aligns local agent execution telemetry with:
- OpenTelemetry GenAI Semantic Conventions (`gen_ai.agent.*`, `gen_ai.task.id`,
  `gen_ai.action.type`, `gen_ai.evaluation.result`, offline replay materialization).
- Overmind's `eval_attributes`, `intent`, `expectations`, and null-vs-zero semantics.
- HUGUR `T51` invariant: secret scanning + envelope defanging before writing JSONL logs.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from research import ingest
except ModuleNotFoundError:
    import ingest


_TRACE_WRITE_LOCK = threading.Lock()
_EXPECT_KINDS = frozenset({"contains", "regex", "schema", "constraint", "checkpoints"})
_EXPECT_SCOPES = frozenset({"span", "trace", "conversation"})


def _get_traces_dir() -> Path:
    cfg = Path(os.environ.get("PAI_CONFIG_DIR") or (Path.home() / ".pai"))
    tdir = cfg / "traces"
    tdir.mkdir(parents=True, exist_ok=True)
    return tdir


def _scrub_span_text(val: Any, limit: int = 12000) -> str:
    raw = str(val or "")
    if ingest.scan_secret_content(raw) is not None:
        return "[REDACTED_SECRET]"
    return ingest.defang_envelope_markers(raw)[:limit]


def _scrub_json_obj(obj: Any, depth: int = 0) -> Any:
    if depth > 6:
        return "[MAX_DEPTH]"
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        return _scrub_span_text(obj, limit=6000)
    if isinstance(obj, list):
        return [_scrub_json_obj(x, depth + 1) for x in obj[:64]]
    if isinstance(obj, dict):
        return {
            _scrub_span_text(k, 128): _scrub_json_obj(v, depth + 1)
            for k, v in list(obj.items())[:64]
        }
    return _scrub_span_text(obj, limit=1024)


@dataclass
class TraceSpan:
    trace_id: str
    span_id: str
    parent_span_id: Optional[str] = None
    name: str = "agent.run"
    span_type: str = "entry_point"  # entry_point | workflow | llm_call | tool | retrieval | desktop_action
    capability_id: str = "chat.general"
    conversation_id: str = ""
    topic_branch_id: str = "main"
    status: str = "ok"  # ok | error
    started_at: float = 0.0
    duration_s: float = 0.0
    model_id: Optional[str] = None
    provider: Optional[str] = None
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    cost_usd: Optional[float] = None
    finish_reason: Optional[str] = None
    intent: str = ""
    input_redacted: str = ""
    output_redacted: str = ""
    tool_name: Optional[str] = None
    tool_args: Optional[Dict[str, Any]] = None
    tool_result: Optional[str] = None
    expectations: List[Dict[str, Any]] = field(default_factory=list)
    reference_trajectory: List[str] = field(default_factory=list)
    checkpoints: List[str] = field(default_factory=list)
    eval_attributes: Dict[str, Any] = field(default_factory=dict)

    def to_otel_record(self) -> Dict[str, Any]:
        """Serializes the span with both Overmind fields and OTel GenAI attributes."""
        base = asdict(self)
        otel_attrs: Dict[str, Any] = {
            "gen_ai.operation.name": self.span_type,
            "gen_ai.agent.id": self.capability_id,
            "gen_ai.conversation.id": self.conversation_id or None,
            "gen_ai.task.id": self.topic_branch_id or None,
            "gen_ai.action.type": self.tool_name or self.span_type,
            "gen_ai.request.model": self.model_id,
            "gen_ai.provider.name": self.provider,
            "gen_ai.usage.input_tokens": self.input_tokens,
            "gen_ai.usage.output_tokens": self.output_tokens,
            "gen_ai.response.finish_reasons": [self.finish_reason]
            if self.finish_reason
            else None,
            "overmind.intent": self.intent or None,
        }
        base["otel_attributes"] = {k: v for k, v in otel_attrs.items() if v is not None}
        return base


class TraceCollector:
    """Thread-safe local JSONL trace sink storing secret-screened spans."""

    def __init__(self, traces_dir: Optional[Path] = None):
        self.traces_dir = traces_dir or _get_traces_dir()
        self.traces_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def new_ids() -> Dict[str, str]:
        return {
            "trace_id": uuid.uuid4().hex[:24],
            "span_id": uuid.uuid4().hex[:16],
        }

    @staticmethod
    def make_expectation(
        kind: str,
        spec: Any,
        *,
        scope: str = "trace",
        gate: bool = False,
        expect_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if kind not in _EXPECT_KINDS:
            raise ValueError(f"Unsupported expectation kind: {kind!r}")
        if scope not in _EXPECT_SCOPES:
            raise ValueError(f"Unsupported expectation scope: {scope!r}")
        clean_spec = _scrub_json_obj(spec)
        eid = expect_id
        if not eid:
            canon = json.dumps(clean_spec, sort_keys=True, ensure_ascii=False)
            eid = hashlib.sha256(f"{kind}:{canon}".encode("utf-8")).hexdigest()[:12]
        return {
            "id": eid,
            "kind": kind,
            "spec": clean_spec,
            "scope": scope,
            "gate": bool(gate),
        }

    def record_span(self, span: TraceSpan) -> Dict[str, Any]:
        """Scrubs all text/tool fields (T51) and appends to daily JSONL trace file."""
        clean = TraceSpan(
            trace_id=_scrub_span_text(span.trace_id or uuid.uuid4().hex[:24], 64),
            span_id=_scrub_span_text(span.span_id or uuid.uuid4().hex[:16], 64),
            parent_span_id=_scrub_span_text(span.parent_span_id, 64)
            if span.parent_span_id
            else None,
            name=_scrub_span_text(span.name, 128),
            span_type=span.span_type
            if span.span_type
            in (
                "entry_point",
                "workflow",
                "llm_call",
                "tool",
                "retrieval",
                "desktop_action",
            )
            else "tool",
            capability_id=_scrub_span_text(span.capability_id or "chat.general", 128),
            conversation_id=_scrub_span_text(span.conversation_id, 128),
            topic_branch_id=_scrub_span_text(span.topic_branch_id or "main", 128),
            status="error" if span.status == "error" else "ok",
            started_at=float(span.started_at or time.time()),
            duration_s=max(0.0, float(span.duration_s or 0.0)),
            model_id=_scrub_span_text(span.model_id, 128) if span.model_id else None,
            provider=_scrub_span_text(span.provider, 64) if span.provider else None,
            input_tokens=span.input_tokens
            if isinstance(span.input_tokens, int) and span.input_tokens >= 0
            else None,
            output_tokens=span.output_tokens
            if isinstance(span.output_tokens, int) and span.output_tokens >= 0
            else None,
            cost_usd=float(span.cost_usd)
            if isinstance(span.cost_usd, (int, float))
            else None,
            finish_reason=_scrub_span_text(span.finish_reason, 64)
            if span.finish_reason
            else None,
            intent=_scrub_span_text(span.intent, 2000),
            input_redacted=_scrub_span_text(span.input_redacted, 12000),
            output_redacted=_scrub_span_text(span.output_redacted, 12000),
            tool_name=_scrub_span_text(span.tool_name, 128) if span.tool_name else None,
            tool_args=_scrub_json_obj(span.tool_args)
            if isinstance(span.tool_args, dict)
            else None,
            tool_result=_scrub_span_text(span.tool_result, 8000)
            if span.tool_result is not None
            else None,
            expectations=_scrub_json_obj(span.expectations)
            if isinstance(span.expectations, list)
            else [],
            reference_trajectory=[
                _scrub_span_text(x, 128) for x in (span.reference_trajectory or [])[:64]
            ],
            checkpoints=[
                _scrub_span_text(x, 128) for x in (span.checkpoints or [])[:64]
            ],
            eval_attributes=_scrub_json_obj(span.eval_attributes)
            if isinstance(span.eval_attributes, dict)
            else {},
        )
        record = clean.to_otel_record()
        day_name = (
            datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d") + ".jsonl"
        )
        out_file = self.traces_dir / day_name
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with _TRACE_WRITE_LOCK:
            if not ingest._is_symlink_or_reparse(str(out_file)):
                with out_file.open("a", encoding="utf-8") as fh:
                    fh.write(line)
        return record

    def query_recent_spans(
        self,
        *,
        limit: int = 80,
        capability_id: str = "",
        trace_id: str = "",
        conversation_id: str = "",
    ) -> List[Dict[str, Any]]:
        """Reads recent spans in reverse chronological order without crossing symlinked files."""
        files = sorted(
            self.traces_dir.glob("*.jsonl"), key=lambda p: p.name, reverse=True
        )
        out: List[Dict[str, Any]] = []
        cap_f = capability_id.strip().lower()
        tr_f = trace_id.strip()
        conv_f = conversation_id.strip()
        for f in files[:7]:
            if ingest._is_symlink_or_reparse(str(f)):
                continue
            try:
                lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for raw in reversed(lines):
                if not raw.strip():
                    continue
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                if cap_f and str(rec.get("capability_id") or "").lower() != cap_f:
                    continue
                if tr_f and str(rec.get("trace_id") or "") != tr_f:
                    continue
                if conv_f and str(rec.get("conversation_id") or "") != conv_f:
                    continue
                out.append(rec)
                if len(out) >= limit:
                    return out
        return out

    def get_trace_spans(self, trace_id: str) -> List[Dict[str, Any]]:
        """Returns all spans of a single trace sorted chronologically by started_at."""
        spans = self.query_recent_spans(limit=2000, trace_id=trace_id)
        spans.sort(
            key=lambda s: (
                float(s.get("started_at") or 0.0),
                str(s.get("span_id") or ""),
            )
        )
        return spans
