"""Model Resource, GGUF Header Parser, KV-Cache Physics & Context Budget Engine.

Synthesizes Overmind (`modal_shared/serving/capacity.py`, `gpu_selector.py`,
`modal_shared/context_budget.py`), `llama.cpp` server internals (`/slots`, `/metrics`,
`--cache-ram`, `--fit-target`, `q8_0`/`q4_0`), and HUGUR's deep hardware telemetry.

Security invariants (T52, T54):
- Pure-Python GGUF binary header parser fails closed on symlinks, bad magic, `version > 3`,
  `tensor_count > 32768`, `kv_count > 16384`, keys/kept strings > 64 KiB,
  array nesting >= 8, > 8 MiB read bytes, or > 64 MiB seek-only skipped bytes.
- Runtime admission and architecture resolution fail closed on invalid GGUF files by default.
- Canonical prefix sorting operates only within an active TopicBranch after secret screening.
"""

from __future__ import annotations

import os
import re
import struct
import threading
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from research import hardware_deep_probe, ingest

MiB = 1024 * 1024
GiB = 1024 * 1024 * 1024

DEFAULT_OUTPUT_TOKENS = 2048
CONTEXT_HEADROOM = 512
MAX_HEADER_SCAN_BYTES = 8 * MiB
MAX_HEADER_SKIP_BYTES = 64 * MiB
MAX_GGUF_VERSION = 3
MAX_GGUF_TENSORS = 32768
MAX_GGUF_KV_COUNT = 16384
MAX_GGUF_STRING_BYTES = 65536
MAX_GGUF_SKIP_ARRAY_LEN = 262144
MAX_GGUF_ARRAY_DEPTH = 8
GGUF_METADATA_CACHE_MAX = 512

_GGUF_METADATA_CACHE_LOCK = threading.Lock()
_GGUF_METADATA_CACHE: OrderedDict[tuple[str, int, int], dict[str, Any]] = OrderedDict()

KV_DTYPE_BYTES: dict[str, float] = {
    "f16": 2.0,
    "bf16": 2.0,
    "fp8": 1.0,
    "q8_0": 1.0625,
    "q4_0": 0.5625,
}

# GGUF value type codes (https://github.com/ggml-org/ggml/blob/master/docs/gguf.md)
_GGUF_TYPE_SIZES: dict[int, int] = {
    0: 1,  # UINT8
    1: 1,  # INT8
    2: 2,  # UINT16
    3: 2,  # INT16
    4: 4,  # UINT32
    5: 4,  # INT32
    6: 4,  # FLOAT32
    7: 1,  # BOOL
    10: 8,  # UINT64
    11: 8,  # INT64
    12: 8,  # FLOAT64
}


@dataclass(frozen=True)
class ModelArchSpec:
    model_id: str
    arch: str
    num_layers: int
    num_full_attn_layers: int
    num_kv_heads: int
    head_dim: int
    native_ctx: int
    params_b: float
    source: str = "heuristic"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# Verified architecture constants (mirroring Overmind models.json + HUGUR catalogs)
CURATED_MODEL_ARCHS: tuple[tuple[tuple[str, ...], dict[str, Any]], ...] = (
    (
        ("bonsai", "27b"),
        {
            "arch": "qwen3",
            "num_layers": 64,
            "num_full_attn_layers": 64,
            "num_kv_heads": 4,
            "head_dim": 128,
            "native_ctx": 131072,
            "params_b": 27.0,
        },
    ),
    (
        ("qwen3.5", "4b"),
        {
            "arch": "qwen35",
            "num_layers": 32,
            "num_full_attn_layers": 8,
            "num_kv_heads": 4,
            "head_dim": 128,
            "native_ctx": 262144,
            "params_b": 4.0,
        },
    ),
    (
        ("qwen3.5", "9b"),
        {
            "arch": "qwen35",
            "num_layers": 32,
            "num_full_attn_layers": 8,
            "num_kv_heads": 4,
            "head_dim": 128,
            "native_ctx": 262144,
            "params_b": 9.0,
        },
    ),
    (
        ("qwen3", "8b"),
        {
            "arch": "qwen3",
            "num_layers": 36,
            "num_full_attn_layers": 36,
            "num_kv_heads": 8,
            "head_dim": 128,
            "native_ctx": 40960,
            "params_b": 8.0,
        },
    ),
    (
        ("qwen2.5", "3b"),
        {
            "arch": "qwen2",
            "num_layers": 36,
            "num_full_attn_layers": 36,
            "num_kv_heads": 2,
            "head_dim": 128,
            "native_ctx": 32768,
            "params_b": 3.09,
        },
    ),
    (
        ("qwen2.5", "7b"),
        {
            "arch": "qwen2",
            "num_layers": 28,
            "num_full_attn_layers": 28,
            "num_kv_heads": 4,
            "head_dim": 128,
            "native_ctx": 131072,
            "params_b": 7.6,
        },
    ),
    (
        ("qwen2.5", "14b"),
        {
            "arch": "qwen2",
            "num_layers": 48,
            "num_full_attn_layers": 48,
            "num_kv_heads": 8,
            "head_dim": 128,
            "native_ctx": 131072,
            "params_b": 14.7,
        },
    ),
    (
        ("gemma3", "270m"),
        {
            "arch": "gemma3",
            "num_layers": 18,
            "num_full_attn_layers": 3,
            "num_kv_heads": 1,
            "head_dim": 256,
            "native_ctx": 32768,
            "params_b": 0.27,
        },
    ),
    (
        ("gemma3", "1b"),
        {
            "arch": "gemma3",
            "num_layers": 26,
            "num_full_attn_layers": 5,
            "num_kv_heads": 1,
            "head_dim": 256,
            "native_ctx": 32768,
            "params_b": 1.0,
        },
    ),
    (
        ("gemma3", "4b"),
        {
            "arch": "gemma3",
            "num_layers": 34,
            "num_full_attn_layers": 6,
            "num_kv_heads": 4,
            "head_dim": 256,
            "native_ctx": 131072,
            "params_b": 4.3,
        },
    ),
    (
        ("llama3.2", "1b"),
        {
            "arch": "llama",
            "num_layers": 16,
            "num_full_attn_layers": 16,
            "num_kv_heads": 8,
            "head_dim": 64,
            "native_ctx": 131072,
            "params_b": 1.24,
        },
    ),
    (
        ("llama3.2", "3b"),
        {
            "arch": "llama",
            "num_layers": 28,
            "num_full_attn_layers": 28,
            "num_kv_heads": 8,
            "head_dim": 128,
            "native_ctx": 131072,
            "params_b": 3.21,
        },
    ),
    (
        ("llama", "8b"),
        {
            "arch": "llama",
            "num_layers": 32,
            "num_full_attn_layers": 32,
            "num_kv_heads": 8,
            "head_dim": 128,
            "native_ctx": 131072,
            "params_b": 8.0,
        },
    ),
)


def _read_exact(stream: Any, n: int, budget_remaining: list[int]) -> bytes:
    if n < 0 or n > budget_remaining[0]:
        raise ValueError("GGUF header budget exceeded (T52 guard)")
    data = stream.read(n)
    if len(data) != n:
        raise ValueError("Unexpected EOF in GGUF header")
    budget_remaining[0] -= n
    return data


def _read_gguf_string(stream: Any, budget_remaining: list[int]) -> str:
    length = struct.unpack("<Q", _read_exact(stream, 8, budget_remaining))[0]
    if length > MAX_GGUF_STRING_BYTES:
        raise ValueError(f"GGUF string length exceeds cap ({length})")
    raw = _read_exact(stream, length, budget_remaining)
    return raw.decode("utf-8", errors="replace")


def _skip_gguf_bytes(
    stream: Any, length: int, skip_budget: list[int], file_size: int | None
) -> None:
    if length < 0 or length > skip_budget[0]:
        raise ValueError("GGUF skip budget exceeded (T52 guard)")
    if file_size is not None and stream.tell() + length > file_size:
        raise ValueError("Unexpected EOF in GGUF header")
    stream.seek(length, os.SEEK_CUR)
    skip_budget[0] -= length


def _skip_or_read_gguf_value(
    stream: Any,
    vtype: int,
    budget_remaining: list[int],
    keep: bool,
    depth: int = 0,
    file_size: int | None = None,
    array_len_out: list[int] | None = None,
    skip_budget: list[int] | None = None,
) -> Any:
    if skip_budget is None:
        skip_budget = [MAX_HEADER_SKIP_BYTES]
    if vtype in _GGUF_TYPE_SIZES:
        sz = _GGUF_TYPE_SIZES[vtype]
        raw = _read_exact(stream, sz, budget_remaining)
        if not keep:
            return None
        fmt = {
            0: "<B",
            1: "<b",
            2: "<H",
            3: "<h",
            4: "<I",
            5: "<i",
            6: "<f",
            7: "<?",
            10: "<Q",
            11: "<q",
            12: "<d",
        }[vtype]
        return struct.unpack(fmt, raw)[0]
    if vtype == 8:  # STRING
        length = struct.unpack("<Q", _read_exact(stream, 8, budget_remaining))[0]
        if not keep:
            _skip_gguf_bytes(stream, length, skip_budget, file_size)
            return None
        if length > MAX_GGUF_STRING_BYTES:
            raise ValueError(f"GGUF string exceeds cap ({length})")
        raw = _read_exact(stream, length, budget_remaining)
        return raw.decode("utf-8", errors="replace")
    if vtype == 9:  # ARRAY
        if depth >= MAX_GGUF_ARRAY_DEPTH:
            raise ValueError(
                f"GGUF array nesting depth exceeds safety cap ({MAX_GGUF_ARRAY_DEPTH})"
            )
        elem_type, arr_len = struct.unpack(
            "<IQ", _read_exact(stream, 12, budget_remaining)
        )
        if array_len_out is not None and depth == 0:
            array_len_out.append(int(arr_len))
        if arr_len > MAX_GGUF_SKIP_ARRAY_LEN:
            raise ValueError(f"GGUF array length exceeds safety cap ({arr_len})")
        if elem_type in _GGUF_TYPE_SIZES and not (keep and arr_len <= 128):
            skip_bytes = int(arr_len) * _GGUF_TYPE_SIZES[elem_type]
            _skip_gguf_bytes(stream, skip_bytes, skip_budget, file_size)
            return None
        items = []
        for _ in range(arr_len):
            val = _skip_or_read_gguf_value(
                stream,
                elem_type,
                budget_remaining,
                keep=keep and arr_len <= 128,
                depth=depth + 1,
                file_size=file_size,
                skip_budget=skip_budget,
            )
            if keep and arr_len <= 128:
                items.append(val)
        return items if keep and arr_len <= 128 else None
    raise ValueError(f"Unknown GGUF metadata type id {vtype}")


def _extract_gguf_int(
    kv: dict[str, Any],
    key: str,
    default: int,
    *,
    allow_array: bool = False,
) -> tuple[int, int | None]:
    """Extracts a positive int from GGUF metadata, optionally normalizing a per-layer array.

    Returns ``(value, positive_count)`` where ``positive_count`` is set only when the
    metadata entry is a list.
    """
    val = kv.get(key)
    if val is None:
        return default, None
    if isinstance(val, list):
        if not allow_array:
            raise TypeError(f"Unexpected array GGUF metadata for {key}")
        parsed: list[int] = []
        for elem in val:
            if isinstance(elem, bool) or not isinstance(elem, (int, float)):
                raise TypeError(
                    f"Expected numeric element in GGUF array {key}, got {type(elem).__name__}"
                )
            parsed.append(int(elem))
        positive = [x for x in parsed if x > 0]
        if not positive:
            return default, 0
        return max(positive), len(positive)
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise TypeError(
            f"Expected numeric GGUF metadata for {key}, got {type(val).__name__}"
        )
    iv = int(val)
    return (iv if iv > 0 else default), None


def _clone_gguf_value(val: Any) -> Any:
    if isinstance(val, list):
        return [_clone_gguf_value(item) for item in val]
    if isinstance(val, dict):
        return {k: _clone_gguf_value(v) for k, v in val.items()}
    return val


def _extract_gguf_nonneg_int(kv: dict[str, Any], key: str) -> int | None:
    """Extracts a non-negative int (including 0) from GGUF metadata, or None if absent."""
    val = kv.get(key)
    if val is None or isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    iv = int(val)
    return iv if iv >= 0 else None


def _clone_gguf_metadata(meta: dict[str, Any]) -> dict[str, Any]:
    out = dict(meta)
    raw_keys = meta.get("raw_keys")
    if isinstance(raw_keys, dict):
        out["raw_keys"] = {k: _clone_gguf_value(v) for k, v in raw_keys.items()}
    tok_fp = meta.get("tokenizer_fingerprint")
    if isinstance(tok_fp, dict):
        out["tokenizer_fingerprint"] = dict(tok_fp)
    return out


def inspect_gguf_metadata(gguf_path: str | Path) -> dict[str, Any]:
    """Bounded pure-Python GGUF binary header parser (T52 fail-closed)."""
    p = Path(gguf_path)
    if not p.is_file() or ingest._is_symlink_or_reparse(str(p)):
        return {"valid": False, "error": "Invalid or symlinked GGUF path"}

    try:
        st = p.stat()
        resolved_path = str(p.resolve())
    except OSError as exc:
        return {"valid": False, "error": f"IO error reading GGUF: {exc}"}

    file_size = st.st_size
    mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
    cache_key = (resolved_path, mtime_ns, file_size)

    with _GGUF_METADATA_CACHE_LOCK:
        cached = _GGUF_METADATA_CACHE.get(cache_key)
        if cached is not None:
            _GGUF_METADATA_CACHE.move_to_end(cache_key)
            cloned = _clone_gguf_metadata(cached)
            if cloned.get("valid"):
                cloned["path"] = str(p)
            return cloned

    def _cache_result(payload: dict[str, Any]) -> dict[str, Any]:
        with _GGUF_METADATA_CACHE_LOCK:
            _GGUF_METADATA_CACHE[cache_key] = _clone_gguf_metadata(payload)
            _GGUF_METADATA_CACHE.move_to_end(cache_key)
            while len(_GGUF_METADATA_CACHE) > GGUF_METADATA_CACHE_MAX:
                _GGUF_METADATA_CACHE.popitem(last=False)
        return payload

    budget = [MAX_HEADER_SCAN_BYTES]
    skip_budget = [MAX_HEADER_SKIP_BYTES]
    kv: dict[str, Any] = {}
    wanted_suffixes = (
        "general.architecture",
        "general.name",
        "general.file_type",
        "general.quantization_version",
        "tokenizer.ggml.model",
        "tokenizer.ggml.pre",
        "tokenizer.ggml.bos_token_id",
        "tokenizer.ggml.eos_token_id",
        "tokenizer.ggml.vocab_size",
        ".vocab_size",
        ".block_count",
        ".context_length",
        ".embedding_length",
        ".attention.head_count",
        ".attention.head_count_kv",
        ".attention.key_length",
        ".attention.value_length",
        ".attention.sliding_window",
        ".full_attention_interval",
        ".ssm.conv_kernel",
    )
    tokens_array_len: int | None = None

    try:
        with p.open("rb") as f:
            magic = _read_exact(f, 4, budget)
            if magic != b"GGUF":
                err = "Bad magic header (not GGUF)"
                return _cache_result({"valid": False, "error": err})
            version, tensor_count, kv_count = struct.unpack(
                "<IQQ", _read_exact(f, 20, budget)
            )
            if version == 0 or version > MAX_GGUF_VERSION:
                err = f"Unsupported GGUF version {version}"
                return _cache_result({"valid": False, "error": err})
            if tensor_count > MAX_GGUF_TENSORS or kv_count > MAX_GGUF_KV_COUNT:
                err = f"GGUF header count limit exceeded (tensors={tensor_count}, kv={kv_count})"
                return _cache_result({"valid": False, "error": err})

            for _ in range(kv_count):
                key = _read_gguf_string(f, budget)
                vtype = struct.unpack("<I", _read_exact(f, 4, budget))[0]
                is_tokens_arr = key == "tokenizer.ggml.tokens" and vtype == 9
                keep = (not is_tokens_arr) and any(
                    key == s or key.endswith(s) for s in wanted_suffixes
                )
                arr_len_capture: list[int] | None = [] if is_tokens_arr else None
                val = _skip_or_read_gguf_value(
                    f,
                    vtype,
                    budget,
                    keep=keep,
                    file_size=file_size,
                    array_len_out=arr_len_capture,
                    skip_budget=skip_budget,
                )
                if arr_len_capture:
                    tokens_array_len = arr_len_capture[0]
                if keep and val is not None:
                    kv[key] = val

        arch = str(kv.get("general.architecture") or "llama").lower()
        layers, _ = _extract_gguf_int(kv, f"{arch}.block_count", 32)
        heads, _ = _extract_gguf_int(
            kv, f"{arch}.attention.head_count", 32, allow_array=True
        )
        kv_heads, kv_positive_layers = _extract_gguf_int(
            kv, f"{arch}.attention.head_count_kv", heads, allow_array=True
        )
        head_dim, _ = _extract_gguf_int(
            kv, f"{arch}.attention.key_length", 0, allow_array=True
        )
        if head_dim <= 0:
            emb, _ = _extract_gguf_int(kv, f"{arch}.embedding_length", 4096)
            head_dim = max(64, emb // max(1, heads))
        native_ctx, _ = _extract_gguf_int(kv, f"{arch}.context_length", 8192)
        full_interval_raw = kv.get(f"{arch}.full_attention_interval")
        full_layers = layers
        if full_interval_raw is not None:
            full_interval, _ = _extract_gguf_int(
                kv, f"{arch}.full_attention_interval", 0
            )
            if full_interval > 1:
                full_layers = max(1, layers // full_interval)
        elif kv_positive_layers is not None and kv_positive_layers > 0:
            full_layers = kv_positive_layers

        def _norm_tok(v: Any) -> str | None:
            return str(v).strip().lower() if isinstance(v, str) and v.strip() else None

        tokenizer_model = _norm_tok(kv.get("tokenizer.ggml.model"))
        tokenizer_pre = _norm_tok(kv.get("tokenizer.ggml.pre"))
        bos_token_id = _extract_gguf_nonneg_int(kv, "tokenizer.ggml.bos_token_id")
        eos_token_id = _extract_gguf_nonneg_int(kv, "tokenizer.ggml.eos_token_id")
        vocab_size = _extract_gguf_nonneg_int(kv, "tokenizer.ggml.vocab_size")
        if vocab_size is None or vocab_size <= 0:
            vocab_size = _extract_gguf_nonneg_int(kv, f"{arch}.vocab_size")
        if (vocab_size is None or vocab_size <= 0) and tokens_array_len is not None:
            vocab_size = tokens_array_len if tokens_array_len > 0 else None
        if vocab_size is not None and vocab_size <= 0:
            vocab_size = None
    except (ValueError, TypeError, OverflowError, RecursionError) as exc:
        return _cache_result({"valid": False, "error": str(exc)})
    except OSError as exc:
        return {"valid": False, "error": f"IO error reading GGUF: {exc}"}

    tokenizer_fingerprint = {
        "model": tokenizer_model,
        "pre": tokenizer_pre,
        "vocab_size": vocab_size,
        "bos_token_id": bos_token_id,
        "eos_token_id": eos_token_id,
    }

    result: dict[str, Any] = {
        "valid": True,
        "path": str(p),
        "version": version,
        "file_size_bytes": file_size,
        "file_size_gb": round(file_size / GiB, 3),
        "arch": arch,
        "name": str(kv.get("general.name") or p.stem),
        "num_layers": layers,
        "num_full_attn_layers": full_layers,
        "num_heads": heads,
        "num_kv_heads": kv_heads,
        "head_dim": head_dim,
        "native_ctx": native_ctx,
        "tokenizer_model": tokenizer_model,
        "tokenizer_pre": tokenizer_pre,
        "vocab_size": vocab_size,
        "bos_token_id": bos_token_id,
        "eos_token_id": eos_token_id,
        "tokenizer_fingerprint": tokenizer_fingerprint,
        "raw_keys": kv,
    }
    return _cache_result(result)


def _format_tokenizer_family_label(meta: dict[str, Any]) -> str:
    """Formats a short human-readable tokenizer family label for UI display."""
    raw = str(
        meta.get("tokenizer_pre")
        or meta.get("arch")
        or meta.get("tokenizer_model")
        or "GGUF"
    ).strip()
    if not raw:
        return "GGUF"
    low = raw.lower()
    if "qwen2" in low or "qwen" in low:
        return "Qwen2" if "qwen2" in low else "Qwen"
    if "llama" in low:
        return "Llama"
    if "gemma" in low:
        return "Gemma"
    if "mistral" in low:
        return "Mistral"
    if "deepseek" in low:
        return "DeepSeek"
    if "phi" in low:
        return "Phi"
    return raw.upper() if len(raw) <= 4 else raw.capitalize()


def check_draft_model_compatibility(
    target_meta: dict[str, Any],
    draft_meta: dict[str, Any],
) -> tuple[bool, str]:
    """Compares target and candidate draft GGUF tokenizer fingerprints and size constraints.

    Rejects invalid headers, self-pairing, equal/larger draft models, missing tokenizer
    fingerprints, or mismatched tokenizer model/vocab_size/BOS/EOS token IDs.
    """
    if not isinstance(target_meta, dict) or not target_meta.get("valid"):
        return False, "Target model GGUF metadata is invalid or unavailable."
    if not isinstance(draft_meta, dict) or not draft_meta.get("valid"):
        return False, "Draft model GGUF metadata is invalid or unavailable."

    target_path_str = str(target_meta.get("path") or "").strip()
    draft_path_str = str(draft_meta.get("path") or "").strip()
    if target_path_str and draft_path_str:
        try:
            if Path(target_path_str).resolve() == Path(draft_path_str).resolve():
                return False, "Draft model cannot be the same file as the target model."
        except OSError:
            if target_path_str.lower() == draft_path_str.lower():
                return False, "Draft model cannot be the same file as the target model."
        if Path(target_path_str).name.lower() == Path(draft_path_str).name.lower():
            return False, "Draft model cannot be the same model as the target model."

    target_bytes = int(target_meta.get("file_size_bytes") or 0)
    draft_bytes = int(draft_meta.get("file_size_bytes") or 0)
    if target_bytes > 0 and draft_bytes > 0 and draft_bytes >= target_bytes:
        return False, "Draft model must be smaller than the target model."

    t_tok_model = target_meta.get("tokenizer_model")
    d_tok_model = draft_meta.get("tokenizer_model")
    if not t_tok_model or not d_tok_model:
        return (
            False,
            "Tokenizer model metadata is missing; cannot verify compatibility.",
        )
    if str(t_tok_model).strip().lower() != str(d_tok_model).strip().lower():
        return (
            False,
            f"Tokenizer model mismatch ({t_tok_model} vs {d_tok_model}).",
        )

    t_vocab = target_meta.get("vocab_size")
    d_vocab = draft_meta.get("vocab_size")
    if (
        not isinstance(t_vocab, int)
        or t_vocab <= 0
        or not isinstance(d_vocab, int)
        or d_vocab <= 0
    ):
        return (
            False,
            "Vocabulary size metadata is missing; cannot verify compatibility.",
        )
    if t_vocab != d_vocab:
        return (
            False,
            f"Vocabulary size mismatch ({t_vocab} vs {d_vocab} tokens).",
        )

    t_bos = target_meta.get("bos_token_id")
    d_bos = draft_meta.get("bos_token_id")
    if t_bos != d_bos:
        return False, f"BOS token ID mismatch ({t_bos} vs {d_bos})."

    t_eos = target_meta.get("eos_token_id")
    d_eos = draft_meta.get("eos_token_id")
    if t_eos != d_eos:
        return False, f"EOS token ID mismatch ({t_eos} vs {d_eos})."

    t_pre = target_meta.get("tokenizer_pre")
    d_pre = draft_meta.get("tokenizer_pre")
    if t_pre and d_pre and str(t_pre).strip().lower() != str(d_pre).strip().lower():
        return False, f"Pre-tokenizer mismatch ({t_pre} vs {d_pre})."

    family_label = _format_tokenizer_family_label(target_meta)
    return True, f"Shared {family_label} vocabulary"


def check_draft_gguf_compatibility(
    target_path: str | Path,
    draft_path: str | Path,
) -> tuple[bool, str]:
    """Inspects two GGUF files and verifies speculative decoding compatibility."""
    target_meta = inspect_gguf_metadata(target_path)
    draft_meta = inspect_gguf_metadata(draft_path)
    return check_draft_model_compatibility(target_meta, draft_meta)


def resolve_model_arch(
    model_name: str,
    gguf_path: Path | None = None,
    weight_gb: float = 0.0,
    strict_gguf: bool = True,
) -> ModelArchSpec:
    """Resolves exact architecture from GGUF binary header first, then curated table, then size heuristic."""
    if gguf_path is not None:
        meta = inspect_gguf_metadata(gguf_path)
        if meta.get("valid"):
            est_b = (
                round(float(meta["file_size_gb"]) * 1.9, 2)
                if meta.get("file_size_gb")
                else 4.0
            )
            return ModelArchSpec(
                model_id=model_name or meta["name"],
                arch=meta["arch"],
                num_layers=meta["num_layers"],
                num_full_attn_layers=meta["num_full_attn_layers"],
                num_kv_heads=meta["num_kv_heads"],
                head_dim=meta["head_dim"],
                native_ctx=meta["native_ctx"],
                params_b=est_b,
                source="gguf-header",
            )
        if strict_gguf:
            err = meta.get("error") or "Invalid GGUF header"
            raise ValueError(f"GGUF validation failed (T52): {err}")

    low = (model_name or "").lower().replace(":", "-").replace("_", "-")
    for tokens, cfg in CURATED_MODEL_ARCHS:
        if all(tok in low for tok in tokens):
            return ModelArchSpec(
                model_id=model_name,
                source="curated-arch",
                **cfg,
            )

    m = re.search(r"(\d+(?:\.\d+)?)b\b", low)
    params_b = (
        float(m.group(1)) if m else max(1.0, weight_gb * 1.7 if weight_gb > 0 else 7.0)
    )
    if params_b >= 65:
        layers, kv_heads, ctx = 80, 8, 32768
    elif params_b >= 24:
        layers, kv_heads, ctx = 64, 8, 32768
    elif params_b >= 12:
        layers, kv_heads, ctx = 48, 8, 32768
    elif params_b >= 6:
        layers, kv_heads, ctx = 32, 8, 32768
    else:
        layers, kv_heads, ctx = 26, 4, 32768

    return ModelArchSpec(
        model_id=model_name,
        arch="transformer",
        num_layers=layers,
        num_full_attn_layers=layers,
        num_kv_heads=kv_heads,
        head_dim=128,
        native_ctx=ctx,
        params_b=params_b,
        source="param-heuristic",
    )


ALLOWED_OVERRIDE_KV_DTYPES = ("f16", "q8_0", "q4_0")


def kv_cache_gb(
    arch: ModelArchSpec,
    n_ctx: int,
    kv_dtype: str = "q8_0",
    n_parallel: int = 1,
    kv_dtype_k: str | None = None,
    kv_dtype_v: str | None = None,
) -> float:
    """Computes exact KV cache footprint in GiB using Overmind sequence_cap() physics."""
    k_dt = (kv_dtype_k or kv_dtype or "q8_0").strip().lower()
    v_dt = (kv_dtype_v or kv_dtype or "q8_0").strip().lower()
    bpe_k = KV_DTYPE_BYTES.get(k_dt, 1.0625)
    bpe_v = KV_DTYPE_BYTES.get(v_dt, 1.0625)
    avg_bpe = (bpe_k + bpe_v) / 2.0
    per_tok = (
        2.0
        * max(1, arch.num_full_attn_layers)
        * max(1, arch.num_kv_heads)
        * max(32, arch.head_dim)
        * avg_bpe
    )
    return round((per_tok * max(256, int(n_ctx)) * max(1, int(n_parallel))) / GiB, 3)


DEFAULT_DRAFT_MAX_TOKENS = 16
DEFAULT_DRAFT_P_MIN = 0.25


def solve_optimal_runtime_profile(
    model_name: str,
    weight_gb: float,
    hw_snapshot: dict[str, Any] | None = None,
    gguf_path: Path | None = None,
    profile: str = "auto_balanced",
    requested_ctx: int | None = None,
    n_parallel: int = 1,
    overrides: dict[str, Any] | None = None,
    draft_model_name: str | None = None,
    draft_weight_gb: float | None = None,
    draft_gguf_path: Path | None = None,
) -> dict[str, Any]:
    """Solves Pareto-optimal runtime configuration (`ngl`, `n_ctx`, `kv_dtype`, `cache_ram_mb`, `fit_mode`)."""
    ovr = dict(overrides) if isinstance(overrides, dict) else {}
    has_custom_override = bool(ovr)
    prof = (profile or "auto_balanced").strip().lower()
    if prof == "max_context":
        kv_dtype = "q4_0"
        candidate_ctxs = [32768, 16384, 8192, 4096]
    elif prof == "max_speed":
        kv_dtype = "q8_0"
        candidate_ctxs = [8192, 4096, 2048]
    elif prof == "qlora_training_guard":
        kv_dtype = "q8_0"
        candidate_ctxs = [4096, 2048]
    else:
        prof = "auto_balanced"
        kv_dtype = "q8_0"
        candidate_ctxs = [16384, 8192, 4096, 2048]

    kv_cache_k = kv_dtype
    kv_cache_v = kv_dtype
    if "kv_cache_k" in ovr and ovr["kv_cache_k"] is not None:
        raw_k = str(ovr["kv_cache_k"]).strip().lower()
        if raw_k not in ALLOWED_OVERRIDE_KV_DTYPES:
            raise ValueError(
                f"Unsupported K cache quantization type '{raw_k}'; must be one of {ALLOWED_OVERRIDE_KV_DTYPES}"
            )
        kv_cache_k = raw_k
    if "kv_cache_v" in ovr and ovr["kv_cache_v"] is not None:
        raw_v = str(ovr["kv_cache_v"]).strip().lower()
        if raw_v not in ALLOWED_OVERRIDE_KV_DTYPES:
            raise ValueError(
                f"Unsupported V cache quantization type '{raw_v}'; must be one of {ALLOWED_OVERRIDE_KV_DTYPES}"
            )
        kv_cache_v = raw_v
    if kv_cache_k == kv_cache_v:
        kv_dtype = kv_cache_k
    else:
        kv_dtype = f"{kv_cache_k}/{kv_cache_v}"

    flash_attention = (
        bool(ovr["flash_attention"])
        if "flash_attention" in ovr and ovr["flash_attention"] is not None
        else True
    )
    ovr_kv_offload: bool | None = (
        bool(ovr["offload_kv_cache_to_gpu"])
        if "offload_kv_cache_to_gpu" in ovr
        and ovr["offload_kv_cache_to_gpu"] is not None
        else None
    )
    ovr_ctx_size: int | None = None
    if "ctx_size" in ovr and ovr["ctx_size"] is not None:
        if isinstance(ovr["ctx_size"], bool) or not isinstance(ovr["ctx_size"], int):
            raise ValueError("'ctx_size' override must be an integer")
        ovr_ctx_size = max(512, int(ovr["ctx_size"]))
    ovr_ngl: int | None = None
    if "n_gpu_layers" in ovr and ovr["n_gpu_layers"] is not None:
        if isinstance(ovr["n_gpu_layers"], bool) or not isinstance(
            ovr["n_gpu_layers"], int
        ):
            raise ValueError("'n_gpu_layers' override must be an integer")
        ovr_ngl = max(0, int(ovr["n_gpu_layers"]))

    draft_max_tokens = DEFAULT_DRAFT_MAX_TOKENS
    if "draft_max_tokens" in ovr and ovr["draft_max_tokens"] is not None:
        if isinstance(ovr["draft_max_tokens"], bool) or not isinstance(
            ovr["draft_max_tokens"], int
        ):
            raise ValueError("'draft_max_tokens' override must be an integer")
        draft_max_tokens = max(1, min(64, int(ovr["draft_max_tokens"])))

    draft_p_min = DEFAULT_DRAFT_P_MIN
    if "draft_p_min" in ovr and ovr["draft_p_min"] is not None:
        if isinstance(ovr["draft_p_min"], bool) or not isinstance(
            ovr["draft_p_min"], (int, float)
        ):
            raise ValueError("'draft_p_min' override must be a number")
        draft_p_min = round(max(0.0, min(1.0, float(ovr["draft_p_min"]))), 4)

    resolved_draft_name: str | None = (
        str(draft_model_name).strip()
        if draft_model_name and str(draft_model_name).strip()
        else (Path(draft_gguf_path).name if draft_gguf_path is not None else None)
    )
    has_draft = bool(
        draft_gguf_path is not None
        or (resolved_draft_name is not None and draft_weight_gb is not None)
    )
    draft_arch: ModelArchSpec | None = None
    draft_weight_mb = 0.0
    if has_draft:
        eff_draft_weight_gb = (
            float(draft_weight_gb)
            if draft_weight_gb is not None and float(draft_weight_gb) > 0.0
            else None
        )
        if eff_draft_weight_gb is None and draft_gguf_path is not None:
            try:
                eff_draft_weight_gb = max(
                    0.05, Path(draft_gguf_path).stat().st_size / GiB
                )
            except OSError:
                eff_draft_weight_gb = 0.5
        if eff_draft_weight_gb is None:
            eff_draft_weight_gb = 0.5
        draft_arch = resolve_model_arch(
            resolved_draft_name or "draft.gguf",
            gguf_path=draft_gguf_path,
            weight_gb=eff_draft_weight_gb,
            strict_gguf=bool(draft_gguf_path is not None),
        )
        draft_weight_mb = max(64.0, eff_draft_weight_gb * 1024.0)

    dwm_reserve_mb = 640.0 if sys_is_windows() else 256.0
    try:
        arch = resolve_model_arch(
            model_name, gguf_path=gguf_path, weight_gb=weight_gb, strict_gguf=True
        )
    except ValueError as exc:
        snap_err = hw_snapshot or {}
        mem_err = snap_err.get("memory") or {}
        cpu_err = snap_err.get("cpu") or {}
        gpus_err = (snap_err.get("gpu") or {}).get("gpus") or []
        primary_gpu_err = gpus_err[0] if gpus_err else None
        raw_phys_err = mem_err.get("avail_phys_mb")
        phys_err = max(0.0, float(raw_phys_err)) if raw_phys_err is not None else 0.0
        commit_tot_err = mem_err.get("commit_total_mb")
        commit_lim_err = mem_err.get("commit_limit_mb")
        if commit_lim_err is not None and commit_tot_err is not None:
            commit_free_err = max(0.0, float(commit_lim_err) - float(commit_tot_err))
        else:
            commit_free_err = phys_err * 1.25
        effective_ram_err = max(0.0, min(phys_err, commit_free_err))
        vram_free_err = 0.0
        vram_source_err = "none"
        if primary_gpu_err:
            if primary_gpu_err.get("vram_free_mb") is not None:
                vram_free_err = float(primary_gpu_err["vram_free_mb"])
                vram_source_err = "live-free"
            elif primary_gpu_err.get("vram_total_mb") is not None:
                vram_free_err = float(primary_gpu_err["vram_total_mb"]) * 0.85
                vram_source_err = "reported-total"
        phys_cores_err = int(
            cpu_err.get("physical_cores") or max(2, (os.cpu_count() or 4) // 2)
        )
        n_threads_err = max(2, min(12, phys_cores_err))
        return {
            "model": model_name,
            "profile": prof,
            "arch": None,
            "fit_mode": "INVALID_GGUF",
            "allowed": False,
            "n_gpu_layers": 0,
            "offload_layers_actual": 0,
            "recommended_ctx_size": 0,
            "kv_dtype": kv_dtype,
            "kv_cache_gb": 0.0,
            "kv_on_gpu": False,
            "gpu_weights_gb": 0.0,
            "ram_weights_gb": 0.0,
            "cache_ram_mb": 0,
            "fit_target_mb": int(dwm_reserve_mb + 256),
            "n_threads": n_threads_err,
            "vram_free_mb": round(vram_free_err, 1),
            "vram_source": vram_source_err,
            "effective_ram_mb": round(effective_ram_err, 1),
            "wddm_spillover_risk": False,
            "advisory": f"INVALID_GGUF: {exc}",
        }

    snap = hw_snapshot or hardware_deep_probe.get_deep_hardware_snapshot(
        cpu_sample_ms=10
    )
    mem = snap.get("memory") or {}
    cpu = snap.get("cpu") or {}
    gpus = (snap.get("gpu") or {}).get("gpus") or []
    primary_gpu = gpus[0] if gpus else None

    raw_phys_avail = mem.get("avail_phys_mb")
    phys_avail_mb = (
        max(0.0, float(raw_phys_avail)) if raw_phys_avail is not None else 0.0
    )
    mem_source = str(mem.get("source") or "")
    if mem_source == "linux-procfs":
        raw_commit_enforced = mem.get("commit_enforced")
        commit_enforced = (
            bool(raw_commit_enforced)
            if raw_commit_enforced is not None
            else (mem.get("overcommit_mode") == 2)
        )
    else:
        commit_enforced = True
    commit_total_mb = mem.get("commit_total_mb")
    commit_limit_mb = mem.get("commit_limit_mb")
    if commit_enforced and commit_limit_mb is not None and commit_total_mb is not None:
        commit_free_mb = max(0.0, float(commit_limit_mb) - float(commit_total_mb))
        effective_ram_mb = max(0.0, min(phys_avail_mb, commit_free_mb))
    else:
        effective_ram_mb = max(0.0, phys_avail_mb)

    vram_free_mb = 0.0
    vram_total_mb = 0.0
    vram_source = "none"
    if primary_gpu:
        if primary_gpu.get("vram_total_mb") is not None:
            vram_total_mb = float(primary_gpu["vram_total_mb"])
        if primary_gpu.get("vram_free_mb") is not None:
            vram_free_mb = float(primary_gpu["vram_free_mb"])
            vram_source = "live-free"
            if vram_total_mb <= 0.0:
                vram_total_mb = vram_free_mb
        elif primary_gpu.get("vram_total_mb") is not None:
            vram_free_mb = float(primary_gpu["vram_total_mb"]) * 0.85
            vram_source = "reported-total"

    if ovr_ctx_size is not None:
        clamped_ovr_ctx = max(512, min(arch.native_ctx, ovr_ctx_size))
        candidate_ctxs = [clamped_ovr_ctx]
    elif requested_ctx and requested_ctx >= 1024:
        candidate_ctxs = [
            min(arch.native_ctx, int(requested_ctx)),
            *[c for c in candidate_ctxs if c < int(requested_ctx)],
        ]
    else:
        candidate_ctxs = [min(arch.native_ctx, c) for c in candidate_ctxs]

    compute_scratch_mb = max(320.0, min(1024.0, weight_gb * 96.0))
    if not flash_attention:
        compute_scratch_mb = round(compute_scratch_mb * 1.25, 1)
    usable_vram_mb = max(0.0, vram_free_mb - dwm_reserve_mb - compute_scratch_mb)
    weight_mb = max(256.0, float(weight_gb) * 1024.0)
    per_layer_mb = weight_mb / max(1, arch.num_layers + 2)

    best: dict[str, Any] | None = None
    for n_ctx in candidate_ctxs:
        kv_mb = (
            kv_cache_gb(
                arch,
                n_ctx,
                kv_dtype=kv_cache_k,
                n_parallel=n_parallel,
                kv_dtype_k=kv_cache_k,
                kv_dtype_v=kv_cache_v,
            )
            * 1024.0
        )
        draft_kv_mb = (
            (
                kv_cache_gb(
                    draft_arch,
                    n_ctx,
                    kv_dtype=kv_cache_k,
                    n_parallel=n_parallel,
                    kv_dtype_k=kv_cache_k,
                    kv_dtype_v=kv_cache_v,
                )
                * 1024.0
            )
            if draft_arch is not None
            else 0.0
        )
        if ovr_ngl is not None:
            ngl = max(0, min(arch.num_layers, ovr_ngl))
            full_gpu = ngl >= arch.num_layers
            if ovr_kv_offload is not None:
                kv_on_gpu = ovr_kv_offload
            else:
                kv_on_gpu = bool(ngl > 0 and usable_vram_mb >= (kv_mb + draft_kv_mb))
            draft_on_gpu = bool(has_draft and (ngl > 0 or kv_on_gpu))
        elif ovr_kv_offload is False:
            kv_on_gpu = False
            draft_on_gpu = bool(
                has_draft and usable_vram_mb >= (draft_weight_mb + 512.0)
            )
            vram_after_draft = (
                max(0.0, usable_vram_mb - draft_weight_mb)
                if draft_on_gpu
                else usable_vram_mb
            )
            if vram_after_draft >= weight_mb:
                full_gpu = True
                ngl = arch.num_layers
            elif vram_after_draft >= 512.0:
                full_gpu = False
                ngl = min(
                    max(0, arch.num_layers - 1),
                    max(0, int(vram_after_draft // per_layer_mb)),
                )
            else:
                full_gpu = False
                ngl = 0
        else:
            draft_reserve_mb = (draft_weight_mb + draft_kv_mb) if has_draft else 0.0
            # Keep KV cache VRAM-resident first if GPU has room beyond KV + draft + 2 layers
            if usable_vram_mb >= (kv_mb + draft_reserve_mb + per_layer_mb * 2):
                vram_for_weights = usable_vram_mb - kv_mb - draft_reserve_mb
                kv_on_gpu = True
                draft_on_gpu = has_draft
                if vram_for_weights >= weight_mb:
                    full_gpu = True
                    ngl = arch.num_layers
                else:
                    full_gpu = False
                    ngl = min(
                        max(0, arch.num_layers - 1),
                        max(0, int(vram_for_weights // per_layer_mb)),
                    )
            elif usable_vram_mb >= 512.0:
                draft_on_gpu = bool(
                    has_draft and usable_vram_mb >= (draft_weight_mb + 512.0)
                )
                vram_for_weights = (
                    max(0.0, usable_vram_mb - draft_weight_mb)
                    if draft_on_gpu
                    else usable_vram_mb
                )
                kv_on_gpu = (
                    bool(ovr_kv_offload) if ovr_kv_offload is not None else False
                )
                full_gpu = False
                max_hybrid_ngl = (
                    arch.num_layers
                    if vram_for_weights >= weight_mb
                    else max(0, arch.num_layers - 1)
                )
                ngl = min(max_hybrid_ngl, max(0, int(vram_for_weights // per_layer_mb)))
            else:
                ngl = 0
                kv_on_gpu = (
                    bool(ovr_kv_offload) if ovr_kv_offload is not None else False
                )
                draft_on_gpu = False
                full_gpu = False

        draft_gpu_weight_mb = draft_weight_mb if draft_on_gpu else 0.0
        draft_gpu_kv_mb = draft_kv_mb if (draft_on_gpu and kv_on_gpu) else 0.0
        draft_vram_mb = draft_gpu_weight_mb + draft_gpu_kv_mb
        draft_ram_mb = (
            (0.0 if draft_on_gpu else draft_weight_mb)
            + (0.0 if (draft_on_gpu and kv_on_gpu) else draft_kv_mb)
            if has_draft
            else 0.0
        )

        if full_gpu:
            gpu_weight_mb = weight_mb
            cpu_weight_mb = (0.0 if kv_on_gpu else kv_mb) + draft_ram_mb
        else:
            gpu_weight_mb = min(weight_mb, ngl * per_layer_mb)
            cpu_weight_mb = (
                max(0.0, weight_mb - gpu_weight_mb)
                + (0.0 if kv_on_gpu else kv_mb)
                + draft_ram_mb
            )
        os_ram_reserve_mb = 1280.0

        ram_fits = (effective_ram_mb - os_ram_reserve_mb) >= cpu_weight_mb
        if (
            ovr_ctx_size is None
            and ovr_ngl is None
            and prof == "max_speed"
            and not full_gpu
            and vram_free_mb > 0
            and n_ctx > candidate_ctxs[-1]
        ):
            continue
        if ram_fits or n_ctx == candidate_ctxs[-1]:
            main_vram_mb = (
                gpu_weight_mb
                + (kv_mb if kv_on_gpu else 0.0)
                + (
                    compute_scratch_mb
                    if (ngl > 0 or kv_on_gpu or draft_on_gpu)
                    else 0.0
                )
            )
            vram_needed_mb = main_vram_mb + draft_vram_mb
            vram_spill_risk = bool(
                (ngl > 0 or kv_on_gpu or draft_on_gpu)
                and (
                    vram_free_mb <= 0
                    or (
                        gpu_weight_mb
                        + (kv_mb if kv_on_gpu else 0.0)
                        + draft_vram_mb
                        + dwm_reserve_mb
                    )
                    > vram_free_mb
                )
            )
            vram_overflow_mb = (
                max(0.0, vram_needed_mb + dwm_reserve_mb - max(0.0, vram_free_mb))
                if vram_spill_risk
                else 0.0
            )
            ram_absorbs_spill = (effective_ram_mb - os_ram_reserve_mb) >= (
                cpu_weight_mb + vram_overflow_mb
            )
            if full_gpu and ram_fits and not vram_spill_risk:
                fit_mode = "GPU_FULL"
                ngl_out = ngl if ovr_ngl is not None else 999
            elif ngl > 0 and ram_fits and not vram_spill_risk:
                fit_mode = "HYBRID_GPU_RAM_OFFLOAD"
                ngl_out = ngl
            elif ngl == 0 and ram_fits and not vram_spill_risk:
                fit_mode = "CPU_RAM_ONLY"
                ngl_out = 0
            elif (
                ngl > 0
                and ram_fits
                and vram_spill_risk
                and vram_free_mb > 0
                and ram_absorbs_spill
            ):
                fit_mode = "HYBRID_GPU_RAM_OFFLOAD"
                ngl_out = ngl
            else:
                fit_mode = "LOW_HEADROOM_WARN"
                ngl_out = ngl

            cache_ram_mb = (
                int(
                    max(
                        0,
                        min(
                            6144,
                            (effective_ram_mb - cpu_weight_mb - os_ram_reserve_mb)
                            * 0.25,
                        ),
                    )
                )
                if ram_fits
                else 0
            )
            phys_cores = int(
                cpu.get("physical_cores") or max(2, (os.cpu_count() or 4) // 2)
            )
            n_threads = max(2, min(12, phys_cores))

            best = {
                "model": model_name,
                "profile": prof,
                "has_custom_override": has_custom_override,
                "arch": arch.to_dict(),
                "fit_mode": fit_mode,
                "allowed": bool(fit_mode != "LOW_HEADROOM_WARN"),
                "n_gpu_layers": ngl_out,
                "offload_layers_actual": min(
                    arch.num_layers, ngl if fit_mode != "GPU_FULL" else arch.num_layers
                ),
                "recommended_ctx_size": int(n_ctx),
                "kv_dtype": kv_dtype,
                "kv_cache_k": kv_cache_k,
                "kv_cache_v": kv_cache_v,
                "flash_attention": flash_attention,
                "kv_cache_gb": round((kv_mb + draft_kv_mb) / 1024.0, 3),
                "kv_on_gpu": kv_on_gpu,
                "gpu_weights_gb": round(
                    (gpu_weight_mb + draft_gpu_weight_mb) / 1024.0, 2
                ),
                "ram_weights_gb": round(cpu_weight_mb / 1024.0, 2),
                "vram_used_est_gb": round(vram_needed_mb / 1024.0, 2),
                "main_vram_est_gb": round(main_vram_mb / 1024.0, 2),
                "draft_model": resolved_draft_name if has_draft else None,
                "draft_weights_gb": round(draft_weight_mb / 1024.0, 2)
                if has_draft
                else 0.0,
                "draft_kv_cache_gb": round(draft_kv_mb / 1024.0, 3)
                if has_draft
                else 0.0,
                "draft_vram_est_gb": round(draft_vram_mb / 1024.0, 2)
                if has_draft
                else 0.0,
                "draft_ram_est_gb": round(draft_ram_mb / 1024.0, 2)
                if has_draft
                else 0.0,
                "draft_on_gpu": bool(draft_on_gpu),
                "draft_max_tokens": draft_max_tokens,
                "draft_p_min": draft_p_min,
                "cache_ram_mb": cache_ram_mb,
                "fit_target_mb": int(dwm_reserve_mb + 256),
                "n_threads": n_threads,
                "vram_free_mb": round(vram_free_mb, 1),
                "vram_total_mb": round(vram_total_mb, 1),
                "vram_source": vram_source,
                "effective_ram_mb": round(effective_ram_mb, 1),
                "vram_spillover_risk": vram_spill_risk,
                "wddm_spillover_risk": vram_spill_risk,  # Deprecated schema v2 alias
                "advisory": _format_fit_advisory(
                    fit_mode,
                    arch,
                    ngl,
                    n_ctx,
                    kv_mb,
                    vram_free_mb,
                    effective_ram_mb,
                    vram_spill_risk,
                ),
            }
            break

    return best  # type: ignore[return-value]


def sys_is_windows() -> bool:
    return os.name == "nt"


def _format_fit_advisory(
    fit_mode: str,
    arch: ModelArchSpec,
    ngl: int,
    n_ctx: int,
    kv_mb: float,
    vram_free_mb: float,
    ram_mb: float,
    spillover_risk: bool,
) -> str:
    base = (
        f"{fit_mode}: ctx={n_ctx}, KV={kv_mb:.0f} MB, layers={min(arch.num_layers, ngl)}/{arch.num_layers} on GPU "
        f"(VRAM free={vram_free_mb:.0f} MB, Commit/RAM free={ram_mb:.0f} MB)."
    )
    if spillover_risk:
        if sys_is_windows():
            base += " Warning: WDDM shared-RAM spillover risk."
        else:
            base += " Warning: VRAM host-RAM spillover risk."
    return base


def build_model_fit_matrix(
    models: Sequence[dict[str, Any]],
    hw_snapshot: dict[str, Any] | None = None,
    profile: str = "auto_balanced",
    per_model_overrides: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Evaluates a list of local GGUF / Ollama models against live hardware using exact KV physics."""
    snap = hw_snapshot or hardware_deep_probe.get_deep_hardware_snapshot(
        cpu_sample_ms=10
    )
    ovr_map = per_model_overrides if isinstance(per_model_overrides, dict) else {}
    ovr_lower = {
        str(k).strip().lower(): v for k, v in ovr_map.items() if isinstance(v, dict)
    }
    results: list[dict[str, Any]] = []
    for item in models:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("tag") or "unknown")
        if item.get("runtime") == "cloud_free" or item.get("model_type") == "image":
            continue
        size_gb = float(item.get("size_gb") or 0.0)
        if size_gb <= 0.0 and item.get("size_bytes"):
            size_gb = float(item["size_bytes"]) / GiB
        if size_gb <= 0.0:
            size_gb = 4.0
        gpath = Path(item["path"]) if item.get("path") else None
        model_ovr = ovr_map.get(name) or ovr_lower.get(name.strip().lower())
        if not model_ovr and gpath is not None:
            model_ovr = ovr_lower.get(gpath.name.lower()) or ovr_lower.get(
                gpath.stem.lower()
            )
        results.append(
            solve_optimal_runtime_profile(
                name,
                size_gb,
                hw_snapshot=snap,
                gguf_path=gpath,
                profile=profile,
                overrides=model_ovr,
            )
        )
    return results


def canonicalize_zone_blocks(items: Sequence[tuple[str, str]]) -> str:
    """Sorts Zone-2 Graph/RAG blocks deterministically by stable key to keep KV prefix caches warm (T54)."""
    clean: list[tuple[str, str]] = []
    for k, text in items:
        key = str(k or "").strip()
        val = str(text or "").strip()
        if not key or not val:
            continue
        if ingest.scan_secret_content(val) is not None:
            continue
        clean.append((key, val))
    clean.sort(key=lambda pair: pair[0].lower())
    return "\n\n".join(val for _, val in clean)


VALID_OVERFLOW_POLICIES = ("truncate_middle", "rolling_window", "stop_at_limit")


def _normalize_overflow_policy(policy: str | None) -> str:
    cleaned = str(policy or "").strip().lower()
    if cleaned in VALID_OVERFLOW_POLICIES:
        return cleaned
    return "truncate_middle"


def enforce_context_budget_with_cascade(
    sections: dict[str, str],
    deployed_n_ctx: int,
    max_output_tokens: int = DEFAULT_OUTPUT_TOKENS,
    chars_per_token: float = 4.0,
    overflow_policy: str = "truncate_middle",
) -> dict[str, Any]:
    """Overmind reserve_output() + 4-Stage Context Pressure Cascader preventing silent prefix truncation."""
    policy = _normalize_overflow_policy(overflow_policy)
    reserve = max(256, min(int(max_output_tokens), max(256, deployed_n_ctx // 2)))
    available_input_tokens = max(256, int(deployed_n_ctx) - reserve - CONTEXT_HEADROOM)
    max_input_chars = int(available_input_tokens * chars_per_token)

    working = {k: str(v or "") for k, v in sections.items()}

    def _total_chars(d: dict[str, str]) -> int:
        return sum(len(x) for x in d.values())

    stages_applied: list[str] = []

    if policy != "stop_at_limit":
        # Stage 1: Shrink optional RAG/Web lowest-priority context first while keeping system + user_query
        if _total_chars(working) > max_input_chars:
            for opt_key in ("grounded_web", "mcp_tool_index", "attached_resources"):
                if _total_chars(working) <= max_input_chars:
                    break
                val = working.get(opt_key, "")
                if len(val) > 800:
                    keep = max(400, len(val) // 2)
                    working[opt_key] = (
                        val[: keep // 2]
                        + "\n...[clipped for output reservation]...\n"
                        + val[-(keep // 2) :]
                    )
                    stages_applied.append(f"stage1_trim_{opt_key}")

        # Stage 2: Policy-aware trimming on bulky project/history observations
        if _total_chars(working) > max_input_chars:
            for mid_key in ("project_files", "history"):
                val = working.get(mid_key, "")
                excess = _total_chars(working) - max_input_chars
                if excess <= 0 or len(val) <= 600:
                    continue
                target_len = max(400, len(val) - excess - 64)
                if policy == "rolling_window" and mid_key == "history":
                    working[mid_key] = (
                        "... [earlier turns dropped to fit rolling window] ...\n"
                        + val[-target_len:]
                    )
                    stages_applied.append("stage2_rolling_window_history")
                else:
                    head = target_len // 3
                    tail = target_len - head
                    working[mid_key] = (
                        val[:head]
                        + "\n...[middle observations elided cleanly]...\n"
                        + val[-tail:]
                    )
                    stages_applied.append(f"stage2_head_tail_{mid_key}")

    final_chars = _total_chars(working)
    est_tokens = int((final_chars + chars_per_token - 1) // chars_per_token)
    overflow = est_tokens > available_input_tokens
    if overflow:
        stages_applied.append("stage4_context_budget_exceeded")
        if policy == "stop_at_limit":
            stages_applied.append("stop_at_limit_halt")

    return {
        "sections": working,
        "deployed_n_ctx": int(deployed_n_ctx),
        "reserved_output_tokens": reserve,
        "available_input_tokens": available_input_tokens,
        "estimated_input_tokens": est_tokens,
        "context_length_exceeded": overflow,
        "stages_applied": stages_applied,
        "overflow_policy": policy,
    }
