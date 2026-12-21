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
from typing import Any, Dict, Iterator, List, Optional, Tuple

try:
    from research import ingest
except ModuleNotFoundError:
    import ingest


_TRACE_WRITE_LOCK = threading.Lock()
_EXPECT_KINDS = frozenset({"contains", "regex", "schema", "constraint", "checkpoints"})
_EXPECT_SCOPES = frozenset({"span", "trace", "conversation"})
_REVERSE_CHUNK_SIZE = 65536  # 64 KiB fixed chunk size for reverse JSONL reads
_INDEX_HEADER = "HUGUR_TRACE_IDX\t1"


def _encode_idx_field(val: str) -> str:
    if not val:
        return ""
    if "%" not in val and "\t" not in val and "\n" not in val and "\r" not in val:
        return val
    return (
        val.replace("%", "%25")
        .replace("\t", "%09")
        .replace("\n", "%0A")
        .replace("\r", "%0D")
    )


def _decode_idx_field(val: str) -> str:
    if "%" not in val:
        return val
    return (
        val.replace("%0D", "\r")
        .replace("%0A", "\n")
        .replace("%09", "\t")
        .replace("%25", "%")
    )


def _iter_jsonl_lines_reverse(
    path: Path, chunk_size: int = _REVERSE_CHUNK_SIZE
) -> Iterator[str]:
    """Yields non-empty UTF-8 lines from a JSONL file in reverse order using fixed chunks."""
    if ingest._is_symlink_or_reparse(str(path)):
        return
    step = max(1, int(chunk_size))
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            pos = fh.tell()
            if pos <= 0:
                return
            carry = b""
            while pos > 0:
                read_size = min(step, pos)
                pos -= read_size
                fh.seek(pos)
                chunk = fh.read(read_size)
                buf = chunk + carry
                parts = buf.split(b"\n")
                carry = parts[0]
                for part in reversed(parts[1:]):
                    stripped = part.rstrip(b"\r")
                    if stripped.strip():
                        yield stripped.decode("utf-8", errors="replace")
            if carry:
                stripped = carry.rstrip(b"\r")
                if stripped.strip():
                    yield stripped.decode("utf-8", errors="replace")
    except OSError:
        return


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
        self._index_lock = threading.Lock()
        self._index_cache: Dict[str, Dict[str, Any]] = {}

    @staticmethod
    def _index_path_for(jsonl_path: Path) -> Path:
        return jsonl_path.with_suffix(".idx")

    @staticmethod
    def _empty_index(file_size: int, mtime_ns: int) -> Dict[str, Any]:
        return {
            "file_size": file_size,
            "mtime_ns": mtime_ns,
            "trace_id": {},
            "capability_id": {},
            "conversation_id": {},
        }

    @staticmethod
    def _add_index_entry(
        idx: Dict[str, Any],
        offset: int,
        length: int,
        trace_id: str,
        cap_lower: str,
        conv_id: str,
    ) -> None:
        pos = (offset, length)
        if trace_id:
            idx["trace_id"].setdefault(trace_id, []).append(pos)
        if cap_lower:
            idx["capability_id"].setdefault(cap_lower, []).append(pos)
        if conv_id:
            idx["conversation_id"].setdefault(conv_id, []).append(pos)

    @staticmethod
    def _format_index_record(
        offset: int,
        length: int,
        file_size: int,
        mtime_ns: int,
        trace_id: str,
        cap_lower: str,
        conv_id: str,
    ) -> str:
        return (
            f"R\t{offset}\t{length}\t{file_size}\t{mtime_ns}\t"
            f"{_encode_idx_field(trace_id)}\t"
            f"{_encode_idx_field(cap_lower)}\t"
            f"{_encode_idx_field(conv_id)}\n"
        )

    def _load_index_from_disk(
        self, idx_path: Path, expected_size: int, expected_mtime_ns: int
    ) -> Optional[Dict[str, Any]]:
        if ingest._is_symlink_or_reparse(str(idx_path)) or not idx_path.is_file():
            return None
        try:
            text = idx_path.read_text(encoding="utf-8", errors="strict")
        except (OSError, UnicodeDecodeError):
            return None
        lines = text.splitlines()
        if not lines or lines[0] != _INDEX_HEADER:
            return None

        idx = self._empty_index(expected_size, expected_mtime_ns)
        trace_map = idx["trace_id"]
        cap_map = idx["capability_id"]
        conv_map = idx["conversation_id"]
        has_pct = "%" in text
        last_size: Optional[int] = None
        last_mtime_ns: Optional[int] = None

        for raw in lines[1:]:
            if not raw:
                continue
            parts = raw.split("\t")
            kind = parts[0]
            if kind == "R":
                if len(parts) != 8:
                    return None
                try:
                    offset = int(parts[1])
                    length = int(parts[2])
                    rec_size = int(parts[3])
                    rec_mtime = int(parts[4])
                except ValueError:
                    return None
                if (
                    offset < 0
                    or length <= 0
                    or offset + length > expected_size
                    or rec_size < offset + length
                ):
                    return None
                if has_pct:
                    tid = _decode_idx_field(parts[5])
                    cap_l = _decode_idx_field(parts[6])
                    conv = _decode_idx_field(parts[7])
                else:
                    tid = parts[5]
                    cap_l = parts[6]
                    conv = parts[7]
                pos = (offset, length)
                if tid:
                    lst = trace_map.get(tid)
                    if lst is None:
                        trace_map[tid] = [pos]
                    else:
                        lst.append(pos)
                if cap_l:
                    lst = cap_map.get(cap_l)
                    if lst is None:
                        cap_map[cap_l] = [pos]
                    else:
                        lst.append(pos)
                if conv:
                    lst = conv_map.get(conv)
                    if lst is None:
                        conv_map[conv] = [pos]
                    else:
                        lst.append(pos)
                last_size = rec_size
                last_mtime_ns = rec_mtime
            elif kind == "M":
                if len(parts) != 3:
                    return None
                try:
                    rec_size = int(parts[1])
                    rec_mtime = int(parts[2])
                except ValueError:
                    return None
                if rec_size < 0 or rec_mtime < 0:
                    return None
                last_size = rec_size
                last_mtime_ns = rec_mtime
            else:
                return None

        if last_size != expected_size or last_mtime_ns != expected_mtime_ns:
            return None
        return idx

    def _write_index_atomic(
        self,
        idx_path: Path,
        file_size: int,
        mtime_ns: int,
        records: List[Tuple[int, int, str, str, str]],
    ) -> None:
        if ingest._is_symlink_or_reparse(str(idx_path)):
            return
        tmp_name = (
            f".{idx_path.name}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
        )
        tmp_path = idx_path.parent / tmp_name
        try:
            with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(_INDEX_HEADER + "\n")
                for offset, length, tid, cap_l, conv in records:
                    fh.write(
                        self._format_index_record(
                            offset,
                            length,
                            offset + length,
                            mtime_ns,
                            tid,
                            cap_l,
                            conv,
                        )
                    )
                fh.write(f"M\t{file_size}\t{mtime_ns}\n")
            if ingest._is_symlink_or_reparse(str(idx_path)):
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                return
            os.replace(tmp_path, idx_path)
        except OSError:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _rebuild_index(self, jsonl_path: Path) -> Optional[Dict[str, Any]]:
        if ingest._is_symlink_or_reparse(str(jsonl_path)):
            return None
        try:
            st_before = jsonl_path.stat()
        except OSError:
            return None

        idx = self._empty_index(st_before.st_size, st_before.st_mtime_ns)
        records: List[Tuple[int, int, str, str, str]] = []
        try:
            with jsonl_path.open("rb") as fh:
                while True:
                    offset = fh.tell()
                    raw = fh.readline()
                    if not raw:
                        break
                    length = len(raw)
                    stripped = raw.strip()
                    if not stripped:
                        continue
                    try:
                        rec = json.loads(stripped.decode("utf-8", errors="replace"))
                    except ValueError:
                        continue
                    if not isinstance(rec, dict):
                        continue
                    tid = str(rec.get("trace_id") or "").strip()
                    cap_l = str(rec.get("capability_id") or "").strip().lower()
                    conv = str(rec.get("conversation_id") or "").strip()
                    self._add_index_entry(idx, offset, length, tid, cap_l, conv)
                    records.append((offset, length, tid, cap_l, conv))
            st_after = jsonl_path.stat()
        except OSError:
            return None

        idx["file_size"] = st_after.st_size
        idx["mtime_ns"] = st_after.st_mtime_ns
        idx_path = self._index_path_for(jsonl_path)
        self._write_index_atomic(
            idx_path, st_after.st_size, st_after.st_mtime_ns, records
        )
        key = str(jsonl_path)
        with self._index_lock:
            self._index_cache[key] = idx
        return idx

    def _get_or_build_index(self, jsonl_path: Path) -> Optional[Dict[str, Any]]:
        if ingest._is_symlink_or_reparse(str(jsonl_path)):
            return None
        try:
            st = jsonl_path.stat()
        except OSError:
            return None
        key = str(jsonl_path)
        with self._index_lock:
            cached = self._index_cache.get(key)
            if (
                cached is not None
                and cached.get("file_size") == st.st_size
                and cached.get("mtime_ns") == st.st_mtime_ns
            ):
                return cached

        idx_path = self._index_path_for(jsonl_path)
        loaded = self._load_index_from_disk(idx_path, st.st_size, st.st_mtime_ns)
        if loaded is not None:
            with self._index_lock:
                self._index_cache[key] = loaded
            return loaded

        return self._rebuild_index(jsonl_path)

    def _update_index_after_append(
        self,
        out_file: Path,
        prev_size: int,
        prev_mtime_ns: Optional[int],
        offset: int,
        length: int,
        new_size: int,
        new_mtime_ns: int,
        record: Dict[str, Any],
    ) -> None:
        """Incrementally updates the per-day offset index under _TRACE_WRITE_LOCK."""
        idx_path = self._index_path_for(out_file)
        if ingest._is_symlink_or_reparse(str(idx_path)):
            return

        tid = str(record.get("trace_id") or "").strip()
        cap_l = str(record.get("capability_id") or "").strip().lower()
        conv = str(record.get("conversation_id") or "").strip()
        key = str(out_file)

        if offset == 0:
            idx = self._empty_index(new_size, new_mtime_ns)
            self._add_index_entry(idx, offset, length, tid, cap_l, conv)
            try:
                with idx_path.open("w", encoding="utf-8", newline="\n") as ifh:
                    ifh.write(_INDEX_HEADER + "\n")
                    ifh.write(
                        self._format_index_record(
                            offset, length, new_size, new_mtime_ns, tid, cap_l, conv
                        )
                    )
            except OSError:
                pass
            with self._index_lock:
                self._index_cache[key] = idx
            return

        with self._index_lock:
            cached = self._index_cache.get(key)
        valid_cached = (
            cached is not None
            and cached.get("file_size") == prev_size
            and (prev_mtime_ns is None or cached.get("mtime_ns") == prev_mtime_ns)
        )
        if not valid_cached and prev_mtime_ns is not None:
            cached = self._load_index_from_disk(idx_path, prev_size, prev_mtime_ns)
            valid_cached = cached is not None

        if valid_cached and cached is not None and idx_path.is_file():
            try:
                with idx_path.open("a", encoding="utf-8", newline="\n") as ifh:
                    ifh.write(
                        self._format_index_record(
                            offset, length, new_size, new_mtime_ns, tid, cap_l, conv
                        )
                    )
                with self._index_lock:
                    self._add_index_entry(cached, offset, length, tid, cap_l, conv)
                    cached["file_size"] = new_size
                    cached["mtime_ns"] = new_mtime_ns
                    self._index_cache[key] = cached
                return
            except OSError:
                pass

        # Fallback: rebuild cleanly from out_file (which already includes the new span)
        self._rebuild_index(out_file)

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
            eid = hashlib.sha256(f"{kind}:{canon}".encode()).hexdigest()[:12]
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
        day_name = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d") + ".jsonl"
        out_file = self.traces_dir / day_name
        line_bytes = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
        with _TRACE_WRITE_LOCK:
            if not ingest._is_symlink_or_reparse(str(out_file)):
                prev_size = 0
                prev_mtime_ns: Optional[int] = None
                try:
                    prev_st = out_file.stat()
                    prev_size = prev_st.st_size
                    prev_mtime_ns = prev_st.st_mtime_ns
                except OSError:
                    pass
                with out_file.open("ab") as fh:
                    fh.seek(0, os.SEEK_END)
                    offset = fh.tell()
                    fh.write(line_bytes)
                    fh.flush()
                try:
                    new_st = out_file.stat()
                    self._update_index_after_append(
                        out_file=out_file,
                        prev_size=prev_size,
                        prev_mtime_ns=prev_mtime_ns,
                        offset=offset,
                        length=len(line_bytes),
                        new_size=new_st.st_size,
                        new_mtime_ns=new_st.st_mtime_ns,
                        record=record,
                    )
                except OSError:
                    pass
        return record

    @staticmethod
    def _matches_filters(
        rec: Dict[str, Any], cap_f: str, tr_f: str, conv_f: str
    ) -> bool:
        if cap_f and str(rec.get("capability_id") or "").lower() != cap_f:
            return False
        if tr_f and str(rec.get("trace_id") or "") != tr_f:
            return False
        if conv_f and str(rec.get("conversation_id") or "") != conv_f:
            return False
        return True

    def _query_file_indexed(
        self,
        f: Path,
        idx: Dict[str, Any],
        cap_f: str,
        tr_f: str,
        conv_f: str,
        remaining: int,
    ) -> List[Dict[str, Any]]:
        """Seeks directly to indexed byte offsets for matching lines in reverse order."""
        candidate_lists: List[List[Tuple[int, int]]] = []
        if tr_f:
            candidate_lists.append(idx["trace_id"].get(tr_f, []))
        if cap_f:
            candidate_lists.append(idx["capability_id"].get(cap_f, []))
        if conv_f:
            candidate_lists.append(idx["conversation_id"].get(conv_f, []))

        if not candidate_lists or any(not lst for lst in candidate_lists):
            return []

        if len(candidate_lists) == 1:
            positions = candidate_lists[0]
        else:
            candidate_lists.sort(key=len)
            common = set(candidate_lists[0])
            for lst in candidate_lists[1:]:
                common.intersection_update(lst)
                if not common:
                    return []
            positions = sorted(common, key=lambda p: p[0])

        matched: List[Dict[str, Any]] = []
        try:
            with f.open("rb") as fh:
                for offset, length in reversed(positions):
                    fh.seek(offset)
                    raw_bytes = fh.read(length)
                    if not raw_bytes:
                        continue
                    raw = raw_bytes.decode("utf-8", errors="replace").strip()
                    if not raw:
                        continue
                    try:
                        rec = json.loads(raw)
                    except ValueError:
                        continue
                    if not isinstance(rec, dict):
                        continue
                    if not self._matches_filters(rec, cap_f, tr_f, conv_f):
                        continue
                    matched.append(rec)
                    if len(matched) >= remaining:
                        break
        except OSError:
            return []
        return matched

    def query_recent_spans(
        self,
        *,
        limit: int = 80,
        capability_id: str = "",
        trace_id: str = "",
        conversation_id: str = "",
    ) -> List[Dict[str, Any]]:
        """Reads recent spans in reverse chronological order without crossing symlinked files."""
        if limit <= 0:
            return []
        files = sorted(
            self.traces_dir.glob("*.jsonl"), key=lambda p: p.name, reverse=True
        )
        out: List[Dict[str, Any]] = []
        cap_f = capability_id.strip().lower()
        tr_f = trace_id.strip()
        conv_f = conversation_id.strip()
        has_filter = bool(cap_f or tr_f or conv_f)

        for f in files[:7]:
            if ingest._is_symlink_or_reparse(str(f)):
                continue
            if has_filter:
                idx = self._get_or_build_index(f)
                if idx is not None:
                    hits = self._query_file_indexed(
                        f, idx, cap_f, tr_f, conv_f, limit - len(out)
                    )
                    out.extend(hits)
                    if len(out) >= limit:
                        return out[:limit]
                    continue

            for raw in _iter_jsonl_lines_reverse(f):
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                if not self._matches_filters(rec, cap_f, tr_f, conv_f):
                    continue
                out.append(rec)
                if len(out) >= limit:
                    return out
        return out

    def summarize_recent_spans(
        self,
        *,
        limit: int = 60,
        capability_id: str = "",
        conversation_id: str = "",
    ) -> Dict[str, Any]:
        """Returns compact count/error/latest-capability summary without full span payloads."""
        spans = self.query_recent_spans(
            limit=limit,
            capability_id=capability_id,
            conversation_id=conversation_id,
        )
        if not spans:
            return {
                "count": 0,
                "error_count": 0,
                "latest_capability_id": "",
                "latest_name": "",
                "latest_status": "",
                "latest_started_at": None,
            }
        latest = spans[0]
        err_count = sum(
            1 for s in spans if s.get("status") == "error" or s.get("ok") is False
        )
        return {
            "count": len(spans),
            "error_count": err_count,
            "latest_capability_id": str(
                latest.get("capability_id") or latest.get("name") or "span"
            ),
            "latest_name": str(latest.get("name") or ""),
            "latest_status": str(latest.get("status") or ""),
            "latest_started_at": latest.get("started_at"),
        }

    def get_trace_spans(self, trace_id: str) -> List[Dict[str, Any]]:
        """Returns all spans of a single trace sorted chronologically by started_at."""
        if not trace_id.strip():
            return []
        spans = self.query_recent_spans(limit=2000, trace_id=trace_id)
        spans.sort(
            key=lambda s: (
                float(s.get("started_at") or 0.0),
                str(s.get("span_id") or ""),
            )
        )
        return spans
