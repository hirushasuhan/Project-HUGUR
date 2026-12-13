"""Token & Context Optimization Engine for HUGUR AI Workstation.

Implements pure-Python (stdlib-only) algorithms inspired by Toonify & Headroom:
  1. TOON (Token-Oriented Object Notation) Encoder: Serializes uniform JSON lists/tables
     into compact CSV-like notation when it saves >= 15% tokens over JSON.
  2. Statistical SmartCrusher: Compresses bulky logs, diffs, and JSON arrays while preserving
     first/last items, critical anomalies (FATAL/ERROR/Traceback/WARN/CWE-), and query matches
     so critical middle lines are not silently discarded by head/tail truncation.
  3. Bounded Reversible CCR (Compress-Cache-Retrieve): Ephemeral in-memory store allowing
     agent tool loops to retrieve full uncompressed text by ref ID within session bounds.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

_ANOMALY_RE = re.compile(
    r"\b(fatal|error|err|exception|traceback|failed|failure|critical|panic|denied|blocked|"
    r"warning|warn|cwe-\d+|cve-\d{4}-\d+|contradicted|timeout|refused|segfault)\b",
    re.IGNORECASE,
)

_QUERY_STOP = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "are",
        "was",
        "were",
        "have",
        "has",
        "what",
        "who",
        "when",
        "where",
        "why",
        "how",
        "which",
        "check",
        "show",
        "find",
        "list",
        "please",
        "logs",
        "output",
        "file",
    }
)


def estimate_tokens_fast(text: str) -> int:
    """Fast token count approximation (~4 UTF-8 characters per token)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def _escape_toon_cell(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, (list, dict)):
        raw = json.dumps(val, separators=(",", ":"), ensure_ascii=False)
    else:
        raw = str(val)
    raw = raw.replace("\r\n", " ").replace("\n", " ").strip()
    if "," in raw or '"' in raw:
        raw = '"' + raw.replace('"', '""') + '"'
    return raw


def _encode_uniform_list_toon(
    rows: List[Dict[str, Any]], name: str = "items", max_rows: int = 120
) -> Optional[str]:
    if not rows or not isinstance(rows, list):
        return None
    sample = rows[:max_rows]
    if not all(isinstance(r, dict) and r for r in sample):
        return None
    # Collect stable column order across sample
    cols: List[str] = []
    seen: set[str] = set()
    for r in sample:
        for k in r.keys():
            ks = str(k).strip()
            if ks and ks not in seen:
                seen.add(ks)
                cols.append(ks)
    if not cols or len(cols) > 18:
        return None
    # Require >= 60% density so sparse irregular dicts stay JSON
    filled = sum(sum(1 for c in cols if c in r) for r in sample)
    if filled < 0.6 * (len(sample) * len(cols)):
        return None

    lines = [f"{name}[{len(sample)}]{{{','.join(cols)}}}:"]
    for r in sample:
        vals = [_escape_toon_cell(r.get(c, "")) for c in cols]
        lines.append("  " + ",".join(vals))
    if len(rows) > max_rows:
        lines.append(f"  ... ({len(rows) - max_rows} additional rows omitted)")
    return "\n".join(lines)


def to_toon(
    data: Any, name: str = "items", min_savings_ratio: float = 0.15
) -> Tuple[str, bool]:
    """Serializes uniform object collections into TOON if it saves >= 15% tokens over JSON."""
    raw_json = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    toon_candidate: Optional[str] = None

    if isinstance(data, list):
        toon_candidate = _encode_uniform_list_toon(data, name=name)
    elif isinstance(data, dict) and len(data) <= 4:
        # Handle {"products": [...], ...}
        rendered_blocks: List[str] = []
        used_toon = False
        for k, v in data.items():
            if isinstance(v, list) and len(v) >= 2:
                blk = _encode_uniform_list_toon(v, name=str(k))
                if blk:
                    rendered_blocks.append(blk)
                    used_toon = True
                    continue
            rendered_blocks.append(
                f"{k}: {json.dumps(v, ensure_ascii=False, separators=(',', ':'))}"
            )
        if used_toon:
            toon_candidate = "\n".join(rendered_blocks)

    if not toon_candidate:
        return raw_json, False

    json_tok = max(1, estimate_tokens_fast(raw_json))
    toon_tok = max(1, estimate_tokens_fast(toon_candidate))
    if (json_tok - toon_tok) / json_tok >= min_savings_ratio:
        return toon_candidate, True
    return raw_json, False


class CCRCache:
    """Bounded ephemeral Compress-Cache-Retrieve (CCR) store with LRU & byte caps."""

    def __init__(self, max_items: int = 64, max_total_bytes: int = 512 * 1024) -> None:
        self.max_items = max_items
        self.max_total_bytes = max_total_bytes
        self._store: "OrderedDict[str, str]" = OrderedDict()
        self._total_bytes = 0
        self._lock = threading.Lock()

    def put(self, original_text: str, label: str = "obs") -> str:
        raw = str(original_text or "")
        digest = hashlib.sha256(
            f"{label}:{time.monotonic_ns()}:{len(raw)}".encode("utf-8")
        ).hexdigest()[:10]
        ref_id = f"{re.sub(r'[^a-zA-Z0-9_-]', '', label)[:12] or 'obs'}_{digest}"
        raw_bytes = len(raw.encode("utf-8", errors="ignore"))
        if raw_bytes > self.max_total_bytes // 2:
            raw = raw[: self.max_total_bytes // 2]
            raw_bytes = len(raw.encode("utf-8", errors="ignore"))

        with self._lock:
            while self._store and (
                len(self._store) >= self.max_items
                or self._total_bytes + raw_bytes > self.max_total_bytes
            ):
                _old_k, old_v = self._store.popitem(last=False)
                self._total_bytes = max(
                    0, self._total_bytes - len(old_v.encode("utf-8", errors="ignore"))
                )
            self._store[ref_id] = raw
            self._total_bytes += raw_bytes
        return ref_id

    def get(self, ref_id: str) -> Optional[str]:
        with self._lock:
            val = self._store.get(ref_id)
            if val is not None:
                self._store.move_to_end(ref_id)
            return val

    def clear(self) -> None:
        with self._lock:
            self._store.clear()
            self._total_bytes = 0


_SESSION_CCR_CACHE = CCRCache()


def get_session_ccr_cache() -> CCRCache:
    return _SESSION_CCR_CACHE


def smart_crush_text(
    text: str,
    query: str = "",
    max_chars: int = 2400,
    ccr_cache: Optional[CCRCache] = None,
    label: str = "obs",
) -> Tuple[str, Dict[str, Any]]:
    """Compresses verbose logs/outputs while preserving anomalies, head/tail, and query matches."""
    raw = str(text or "").strip()
    orig_len = len(raw)
    if orig_len <= max_chars or max_chars < 200:
        return raw, {
            "compressed": False,
            "orig_chars": orig_len,
            "out_chars": orig_len,
            "saved_tokens_est": 0,
            "ccr_ref": "",
        }

    lines = raw.splitlines()
    if len(lines) <= 10:
        head_len = max(120, int(max_chars * 0.6))
        tail_len = max(80, max_chars - head_len - 72)
        ref = (ccr_cache or _SESSION_CCR_CACHE).put(raw, label=label)
        crushed = f"{raw[:head_len].rstrip()}\n... [Observation masked (SmartCrushed {orig_len - head_len - tail_len} chars) | ccr:{ref}] ...\n{raw[-tail_len:].lstrip()}"
        saved_tok = max(0, estimate_tokens_fast(raw) - estimate_tokens_fast(crushed))
        return crushed, {
            "compressed": True,
            "orig_chars": orig_len,
            "out_chars": len(crushed),
            "saved_tokens_est": saved_tok,
            "ccr_ref": ref,
        }

    q_tokens = {
        t
        for t in re.findall(r"[a-zA-Z0-9_\-]{3,}", (query or "").lower())
        if t not in _QUERY_STOP
    }

    keep_indices: set[int] = set()
    # 1. Keep first 4 and last 4 lines for framing
    for idx in range(min(4, len(lines))):
        keep_indices.add(idx)
    for idx in range(max(0, len(lines) - 4), len(lines)):
        keep_indices.add(idx)

    # 2. Score middle lines: anomalies + query hits + structural headers
    scored_mid: List[Tuple[int, int]] = []
    for idx in range(4, max(4, len(lines) - 4)):
        line = lines[idx]
        low = line.lower()
        score = 0
        if _ANOMALY_RE.search(line):
            score += 12
        if q_tokens:
            score += 4 * sum(1 for qt in q_tokens if qt in low)
        if line.lstrip().startswith(("###", "##", "def ", "class ", 'File "')):
            score += 3
        if score > 0:
            scored_mid.append((score, idx))

    scored_mid.sort(key=lambda pair: (-pair[0], pair[1]))

    # 3. Greedily add highest-signal lines (+1 neighbor context) within char budget
    used_chars = sum(len(lines[i]) + 1 for i in keep_indices)
    budget = max(240, max_chars - 120)
    for _score, idx in scored_mid:
        if used_chars >= budget:
            break
        for cand in (idx - 1, idx, idx + 1):
            if 0 <= cand < len(lines) and cand not in keep_indices:
                cand_len = len(lines[cand]) + 1
                if used_chars + cand_len <= budget:
                    keep_indices.add(cand)
                    used_chars += cand_len

    ref = (ccr_cache or _SESSION_CCR_CACHE).put(raw, label=label)
    out_lines: List[str] = []
    sorted_keep = sorted(keep_indices)
    prev = -1
    for idx in sorted_keep:
        if prev != -1 and idx > prev + 1:
            skipped = idx - prev - 1
            out_lines.append(
                f"... [{skipped} low-signal lines Observation masked (SmartCrushed) | ccr:{ref}] ..."
            )
        out_lines.append(lines[idx])
        prev = idx

    crushed = "\n".join(out_lines)
    if len(crushed) > max_chars:
        crushed = crushed[: max_chars - 45].rstrip() + f"\n... [ccr:{ref}]"
    saved_tok = max(0, estimate_tokens_fast(raw) - estimate_tokens_fast(crushed))
    return crushed, {
        "compressed": True,
        "orig_chars": orig_len,
        "out_chars": len(crushed),
        "saved_tokens_est": saved_tok,
        "ccr_ref": ref,
    }


def smart_crush_json(
    payload: Any,
    query: str = "",
    max_chars: int = 2400,
    use_toon: bool = True,
    ccr_cache: Optional[CCRCache] = None,
    label: str = "json",
) -> Tuple[str, Dict[str, Any]]:
    """SmartCrushes uniform JSON arrays/dicts preserving anomalies + query hits and encodes in TOON."""
    raw_json = json.dumps(payload, ensure_ascii=False, indent=2)
    orig_len = len(raw_json)
    if (
        isinstance(payload, list)
        and len(payload) > 8
        and all(isinstance(x, dict) for x in payload)
    ):
        q_tokens = {
            t
            for t in re.findall(r"[a-zA-Z0-9_\-]{3,}", (query or "").lower())
            if t not in _QUERY_STOP
        }
        keep_idx: set[int] = set(range(min(3, len(payload)))) | set(
            range(max(0, len(payload) - 3), len(payload))
        )
        for idx, item in enumerate(payload):
            blob = json.dumps(item, ensure_ascii=False)
            if _ANOMALY_RE.search(blob) or (
                q_tokens and any(qt in blob.lower() for qt in q_tokens)
            ):
                keep_idx.add(idx)
        kept = [payload[i] for i in sorted(keep_idx)]
        ref = (
            (ccr_cache or _SESSION_CCR_CACHE).put(raw_json, label=label)
            if len(kept) < len(payload)
            else ""
        )
        encoded, is_toon = (
            to_toon(kept, name=label)
            if use_toon
            else (json.dumps(kept, ensure_ascii=False, separators=(",", ":")), False)
        )
        if ref:
            encoded += f"\n# crushed {len(payload) - len(kept)} uniform entries -> ref ccr:{ref}"
        if len(encoded) > max_chars:
            return smart_crush_text(
                encoded,
                query=query,
                max_chars=max_chars,
                ccr_cache=ccr_cache,
                label=label,
            )
        saved_tok = max(
            0, estimate_tokens_fast(raw_json) - estimate_tokens_fast(encoded)
        )
        return encoded, {
            "compressed": True,
            "toon_used": is_toon,
            "orig_chars": orig_len,
            "out_chars": len(encoded),
            "saved_tokens_est": saved_tok,
            "ccr_ref": ref,
        }

    if use_toon:
        toon_str, is_toon = to_toon(payload, name=label)
        if len(toon_str) <= max_chars:
            saved_tok = max(
                0, estimate_tokens_fast(raw_json) - estimate_tokens_fast(toon_str)
            )
            return toon_str, {
                "compressed": is_toon,
                "toon_used": is_toon,
                "orig_chars": orig_len,
                "out_chars": len(toon_str),
                "saved_tokens_est": saved_tok,
                "ccr_ref": "",
            }
        return smart_crush_text(
            toon_str, query=query, max_chars=max_chars, ccr_cache=ccr_cache, label=label
        )

    return smart_crush_text(
        raw_json, query=query, max_chars=max_chars, ccr_cache=ccr_cache, label=label
    )
