"""Bridge structured logging, rotating log files, and secret redaction."""

from __future__ import annotations

import collections
import hashlib
import logging
import logging.handlers
import os
import queue
import re
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_TOKEN_PROVIDERS: list[Callable[[], list[str]]] = []
_RUNTIME_SECRET_PROVIDERS: list[Callable[[], list[str]]] = []
_RUNTIME_SECRET_CACHE_KEY_PROVIDERS: dict[
    Callable[[], list[str]], Callable[[], Any]
] = {}


def register_token_provider(provider: Callable[[], list[str]]) -> None:
    """Register a callback returning active bridge auth tokens for redaction."""
    if provider not in _TOKEN_PROVIDERS:
        _TOKEN_PROVIDERS.append(provider)
    _invalidate_runtime_secrets_cache()


def register_runtime_secret_provider(
    provider: Callable[[], list[str]],
    cache_key_provider: Callable[[], Any] | None = None,
) -> None:
    """Register a callback returning configured provider API keys for redaction."""
    if provider not in _RUNTIME_SECRET_PROVIDERS:
        _RUNTIME_SECRET_PROVIDERS.append(provider)
    if cache_key_provider is not None:
        _RUNTIME_SECRET_CACHE_KEY_PROVIDERS[provider] = cache_key_provider
    _invalidate_runtime_secrets_cache()


_log = logging.getLogger(__name__)
if _log.level == logging.NOTSET:
    _log.setLevel(logging.INFO)

_LOG_RING_BUFFER_MAX = 2000
_LOG_RING_MAX_ENTRIES = _LOG_RING_BUFFER_MAX
_LOG_FILE_MAX_BYTES = 5 * 1024 * 1024  # 5 MB per rotating log file
_LOG_FILE_BACKUP_COUNT = 3
_MAX_LOG_STREAM_CLIENTS = 8
_DIAGNOSTICS_LOG_TAIL_BYTES = 512 * 1024

_LOG_LEVEL_MAP = {
    "DEBUG": "DEBUG",
    "INFO": "INFO",
    "WARN": "WARN",
    "WARNING": "WARN",
    "ERROR": "ERROR",
    "CRITICAL": "ERROR",
    "FATAL": "ERROR",
}

_SENSITIVE_DIAG_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "api_keys",
        "secret",
        "secrets",
        "password",
        "passwd",
        "authorization",
        "token",
        "access_token",
        "refresh_token",
        "bridge_token",
        "pai_bridge_token",
        "hugur_bridge_token",
        "private_key",
        "prompt",
        "prompts",
        "messages",
        "chat_history",
        "conversations",
        "system_prompt",
        "user_prompt",
        "input_redacted",
        "output_redacted",
    }
)

_SECRET_TEXT_PATTERNS = [
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._\-+/=]{8,}"), r"\1[REDACTED]"),
    (
        re.compile(
            r"(?i)((?:X-PAI-Token|X-HUGUR-Token|Authorization)\s*[:=]\s*)[^\s,;\"']+"
        ),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"\bsk-(?:ant-|proj-|live-|test-)?[A-Za-z0-9_\-]{12,}\b"),
        "[REDACTED_API_KEY]",
    ),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bhf_[A-Za-z0-9]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bgsk_[A-Za-z0-9]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_KEY]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"), "[REDACTED_TOKEN]"),
    (
        re.compile(
            r"(?i)(\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|secret|password|pai_bridge_token|hugur_bridge_token)\b\s*[:=]\s*['\"]?)([^'\"\s,;}{]+)"
        ),
        r"\1[REDACTED]",
    ),
]

_HOME_PATH_PATTERNS = [
    re.compile(r"(?i)[A-Za-z]:\\\\Users\\\\[^\\/\s\"']+"),
    re.compile(r"(?i)[A-Za-z]:\\Users\\[^\\/\s\"']+"),
    re.compile(r"(?i)[A-Za-z]:/Users/[^\\/\s\"']+"),
    re.compile(r"/(?:Users|home)/[^/\s\"']+"),
]


def _normalize_log_level(raw: str | None) -> str:
    if not raw:
        return "INFO"
    return _LOG_LEVEL_MAP.get(str(raw).strip().upper(), "INFO")


def _infer_log_level_and_source(
    msg: str, level: str | None = None, source: str | None = None
) -> tuple[str, str, str]:
    text = str(msg or "").strip()
    inferred_source = (source or "").strip()
    if not inferred_source:
        m_src = re.match(r"^\[([A-Za-z0-9_.\-/: ]{2,40})\]\s*(.*)$", text)
        if m_src:
            cand = m_src.group(1).strip()
            if cand.upper() not in _LOG_LEVEL_MAP:
                inferred_source = cand.lower().replace(" ", "-")
                text = m_src.group(2).strip() or text
    if not inferred_source:
        inferred_source = "bridge-server"

    if level:
        resolved_level = _normalize_log_level(level)
    else:
        upper = text.upper()
        if any(
            tok in upper
            for tok in (
                "[ERROR]",
                "ERROR:",
                "EXCEPTION",
                "TRACEBACK",
                "FAILED TO",
                "FATAL",
            )
        ):
            resolved_level = "ERROR"
        elif any(
            tok in upper
            for tok in (
                "[WARN]",
                "[WARNING]",
                "WARN:",
                "WARNING:",
                "FALLBACK",
                "DEGRADED",
            )
        ):
            resolved_level = "WARN"
        elif "[DEBUG]" in upper or upper.startswith("DEBUG:"):
            resolved_level = "DEBUG"
        else:
            resolved_level = "INFO"

    return resolved_level, inferred_source, text


_WATCHED_SECRET_ENV_VARS: tuple[str, ...] = (
    "PAI_BRIDGE_TOKEN",
    "HUGUR_BRIDGE_TOKEN",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GROQ_API_KEY",
    "HUGGINGFACE_API_KEY",
    "HF_TOKEN",
    "OPENROUTER_API_KEY",
    "DEEPSEEK_API_KEY",
    "MISTRAL_API_KEY",
    "XAI_API_KEY",
    "CLOUDFLARE_API_TOKEN",
)

_RUNTIME_SECRETS_CACHE_TTL_SEC: float = 1.5
_RUNTIME_SECRETS_CACHE_LOCK = threading.Lock()
_RUNTIME_SECRETS_CACHE: _RuntimeRedactionCacheEntry | None = None

_HOME_PATH_VARIANTS_LOCK = threading.Lock()
_HOME_PATH_VARIANTS_KEY: tuple[Any, ...] | None = None
_HOME_PATH_VARIANTS_VALUE: tuple[str, ...] = ()


class _RuntimeRedactionCacheEntry:
    """Immutable snapshot of cached runtime secrets, sorted tokens, and digest."""

    __slots__ = (
        "cache_key",
        "expires_at",
        "runtime_secrets",
        "sorted_all_secrets",
        "signature",
        "default_source_clean",
    )

    def __init__(
        self,
        cache_key: tuple[Any, ...],
        expires_at: float,
        runtime_secrets: tuple[str, ...],
        sorted_all_secrets: tuple[str, ...],
        signature: bytes,
        default_source_clean: bool,
    ) -> None:
        self.cache_key = cache_key
        self.expires_at = expires_at
        self.runtime_secrets = runtime_secrets
        self.sorted_all_secrets = sorted_all_secrets
        self.signature = signature
        self.default_source_clean = default_source_clean


def _invalidate_runtime_secrets_cache() -> None:
    """Clear the cached runtime secret tuple and redaction signature."""
    global _RUNTIME_SECRETS_CACHE
    with _RUNTIME_SECRETS_CACHE_LOCK:
        _RUNTIME_SECRETS_CACHE = None


def _get_home_path_variants() -> tuple[str, ...]:
    """Return cached OS home directory string variants keyed on HOME/USERPROFILE."""
    global _HOME_PATH_VARIANTS_KEY, _HOME_PATH_VARIANTS_VALUE
    key = (
        os.environ.get("HOME"),
        os.environ.get("USERPROFILE"),
        os.environ.get("HOMEDRIVE"),
        os.environ.get("HOMEPATH"),
        Path.home,
    )
    with _HOME_PATH_VARIANTS_LOCK:
        if _HOME_PATH_VARIANTS_KEY == key:
            return _HOME_PATH_VARIANTS_VALUE
    try:
        home_str = str(Path.home())
    except (RuntimeError, OSError):
        _log.debug("redact_diagnostics_text: Path.home() unavailable", exc_info=True)
        return ()
    variants: list[str] = []
    if home_str and len(home_str) > 1:
        for cand in (
            home_str.replace("\\", "\\\\"),
            home_str,
            home_str.replace("\\", "/"),
            home_str.replace("/", "\\"),
        ):
            if cand and cand not in variants:
                variants.append(cand)
    result = tuple(variants)
    with _HOME_PATH_VARIANTS_LOCK:
        _HOME_PATH_VARIANTS_KEY = key
        _HOME_PATH_VARIANTS_VALUE = result
    return result


def _collect_token_provider_secrets() -> list[str]:
    tokens: list[str] = []
    for provider in _TOKEN_PROVIDERS:
        try:
            for tok_val in provider() or []:
                if isinstance(tok_val, str) and len(tok_val) >= 6:
                    tokens.append(tok_val)
        except Exception:
            _log.debug("redact_diagnostics_text: token provider failed", exc_info=True)
    return tokens


def _redact_diagnostics_text_with_sorted_secrets(
    text: str, sorted_secrets: tuple[str, ...] | list[str]
) -> str:
    """Redact pre-sorted exact secrets, regex patterns, and cached OS home paths."""
    if not isinstance(text, str) or not text:
        return ""
    out = text

    # 1. Exact known secrets (already deduplicated and length-sorted descending)
    for secret_val in sorted_secrets:
        if secret_val in out:
            out = out.replace(secret_val, "[REDACTED_TOKEN]")

    # 2. Pattern-based secret redaction
    for pattern, repl in _SECRET_TEXT_PATTERNS:
        out = pattern.sub(repl, out)

    # 3. OS home directory redaction (cached variants)
    for variant in _get_home_path_variants():
        if variant in out:
            out = out.replace(variant, "~")
    for h_pat in _HOME_PATH_PATTERNS:
        out = h_pat.sub("~", out)

    return out


def redact_diagnostics_text(text: str, extra_secrets: list[str] | None = None) -> str:
    """Redact bridge tokens, API keys, bearer credentials, and OS home paths from text."""
    if not isinstance(text, str) or not text:
        return ""
    tokens_to_strip = _collect_token_provider_secrets()
    if extra_secrets:
        for s in extra_secrets:
            if isinstance(s, str) and len(s) >= 6:
                tokens_to_strip.append(s)
    sorted_secrets = sorted(set(tokens_to_strip), key=len, reverse=True)
    return _redact_diagnostics_text_with_sorted_secrets(text, sorted_secrets)


def redact_diagnostics_value(
    val: Any, extra_secrets: list[str] | None = None, _depth: int = 0
) -> Any:
    """Recursively redact secrets, chat prompts, and home paths from JSON-serializable values."""
    if _depth > 20:
        return "[TRUNCATED]"
    if isinstance(val, str):
        return redact_diagnostics_text(val, extra_secrets=extra_secrets)
    if isinstance(val, dict):
        cleaned: dict[str, Any] = {}
        for k, v in val.items():
            k_str = str(k)
            if k_str.lower() in _SENSITIVE_DIAG_KEYS:
                cleaned[k_str] = "[REDACTED]"
            else:
                cleaned[k_str] = redact_diagnostics_value(
                    v, extra_secrets=extra_secrets, _depth=_depth + 1
                )
        return cleaned
    if isinstance(val, list):
        return [
            redact_diagnostics_value(
                item, extra_secrets=extra_secrets, _depth=_depth + 1
            )
            for item in val
        ]
    if isinstance(val, tuple):
        return [
            redact_diagnostics_value(
                item, extra_secrets=extra_secrets, _depth=_depth + 1
            )
            for item in val
        ]
    return val


def _collect_known_runtime_secrets_uncached() -> list[str]:
    """Collect live runtime API keys directly from env and registered providers."""
    found: list[str] = []
    for env_key in _WATCHED_SECRET_ENV_VARS:
        v = os.environ.get(env_key, "").strip()
        if len(v) >= 6:
            found.append(v)
    for provider in _RUNTIME_SECRET_PROVIDERS:
        try:
            for k_val in provider() or []:
                if isinstance(k_val, str) and len(k_val.strip()) >= 6:
                    found.append(k_val.strip())
        except Exception:
            _log.debug(
                "_collect_known_runtime_secrets: secret provider failed",
                exc_info=True,
            )
    return found


def _compute_redaction_secrets_signature(
    extra_secrets: list[str] | tuple[str, ...] | None = None,
) -> bytes:
    """Compute a lightweight digest of the active exact-match redaction secrets."""
    tokens: set[str] = set()
    for tok_name in ("PAI_BRIDGE_TOKEN", "HUGUR_BRIDGE_TOKEN"):
        tok_val = globals().get(tok_name)
        if isinstance(tok_val, str) and len(tok_val) >= 6:
            tokens.add(tok_val)
    if extra_secrets:
        for secret_val in extra_secrets:
            if isinstance(secret_val, str) and len(secret_val) >= 6:
                tokens.add(secret_val)
    digest = hashlib.blake2b(digest_size=16)
    for token in sorted(tokens):
        encoded = token.encode("utf-8", errors="surrogatepass")
        digest.update(len(encoded).to_bytes(4, "big"))
        digest.update(encoded)
    return digest.digest()


def _build_runtime_secrets_cache_key() -> tuple[Any, ...] | None:
    """Build a cheap cache key covering env vars, bridge tokens, and secret providers."""
    provider_keys: list[Any] = []
    for provider in _RUNTIME_SECRET_PROVIDERS:
        key_fn = _RUNTIME_SECRET_CACHE_KEY_PROVIDERS.get(provider)
        if key_fn is None:
            return None
        try:
            provider_keys.append((id(provider), key_fn()))
        except Exception:
            return None
    env_snapshot = tuple(os.environ.get(k, "") for k in _WATCHED_SECRET_ENV_VARS)
    global_tokens = (
        globals().get("PAI_BRIDGE_TOKEN"),
        globals().get("HUGUR_BRIDGE_TOKEN"),
    )
    bridge_tokens = tuple(_collect_token_provider_secrets())
    home_env = (
        os.environ.get("HOME"),
        os.environ.get("USERPROFILE"),
        os.environ.get("HOMEDRIVE"),
        os.environ.get("HOMEPATH"),
        Path.home,
    )
    return (
        env_snapshot,
        global_tokens,
        bridge_tokens,
        tuple(provider_keys),
        home_env,
    )


def _get_cached_runtime_redaction_state() -> _RuntimeRedactionCacheEntry:
    """Return a cached snapshot of runtime secrets, sorted tokens, and blake2b signature."""
    global _RUNTIME_SECRETS_CACHE
    cache_key = _build_runtime_secrets_cache_key()
    now = time.monotonic()
    if cache_key is not None:
        with _RUNTIME_SECRETS_CACHE_LOCK:
            cached = _RUNTIME_SECRETS_CACHE
            if (
                cached is not None
                and cached.cache_key == cache_key
                and now < cached.expires_at
            ):
                return cached

    runtime_list = _collect_known_runtime_secrets_uncached()
    runtime_tuple = tuple(dict.fromkeys(runtime_list))
    token_list = _collect_token_provider_secrets()
    all_secrets = tuple(
        sorted(set(token_list).union(runtime_tuple), key=len, reverse=True)
    )
    sig = _compute_redaction_secrets_signature(runtime_tuple)
    default_source_clean = (
        _redact_diagnostics_text_with_sorted_secrets("bridge-server", all_secrets)
        == "bridge-server"
    )
    # Re-read cache_key after collection so generation updates during cold load match immediately.
    post_key = _build_runtime_secrets_cache_key()
    entry = _RuntimeRedactionCacheEntry(
        cache_key=post_key if post_key is not None else (),
        expires_at=time.monotonic() + _RUNTIME_SECRETS_CACHE_TTL_SEC,
        runtime_secrets=runtime_tuple,
        sorted_all_secrets=all_secrets,
        signature=sig,
        default_source_clean=default_source_clean,
    )
    if post_key is not None:
        with _RUNTIME_SECRETS_CACHE_LOCK:
            _RUNTIME_SECRETS_CACHE = entry
    return entry


def _collect_known_runtime_secrets() -> list[str]:
    """Best-effort collection of live runtime API keys so diagnostics redaction strips them."""
    return list(_get_cached_runtime_redaction_state().runtime_secrets)


def _redaction_secrets_signature(extra_secrets: list[str] | None = None) -> bytes:
    """Compute a lightweight digest of the active exact-match redaction secrets."""
    return _compute_redaction_secrets_signature(extra_secrets)


_ORIG_REDACT_DIAGNOSTICS_TEXT = redact_diagnostics_text
_ORIG_COLLECT_KNOWN_RUNTIME_SECRETS = _collect_known_runtime_secrets
_ORIG_REDACTION_SECRETS_SIGNATURE = _redaction_secrets_signature


def _harden_log_file(path: Path) -> None:
    """Enforce owner-only 0o600 permissions on POSIX log files (no-op on Windows)."""
    if os.name == "nt":
        return
    try:
        if path.is_symlink() or not path.exists():
            return
        mode = path.stat().st_mode
        if (mode & 0o077) != 0:
            os.chmod(path, 0o600)
    except OSError:
        pass


class _SecureRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """RotatingFileHandler enforcing owner-only 0o600 permissions on POSIX."""

    def _open(self):
        if os.name != "nt":
            flags = os.O_CREAT | os.O_WRONLY
            if "a" in self.mode:
                flags |= os.O_APPEND
            elif "w" in self.mode:
                flags |= os.O_TRUNC
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(self.baseFilename, flags, 0o600)
            try:
                if hasattr(os, "fchmod"):
                    try:
                        os.fchmod(fd, 0o600)
                    except OSError:
                        pass
                return os.fdopen(
                    fd,
                    self.mode,
                    encoding=self.encoding,
                    errors=self.errors,
                )
            except Exception:
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise
        return super()._open()

    def doRollover(self) -> None:
        super().doRollover()
        if os.name != "nt":
            _harden_log_file(Path(self.baseFilename))
            for idx in range(1, self.backupCount + 1):
                backup = Path(self.rotation_filename(f"{self.baseFilename}.{idx}"))
                _harden_log_file(backup)


class _BridgeLogStore:
    """Thread-safe bounded ring buffer + rotating file sink + bounded SSE fanout."""

    def __init__(
        self, log_file: Path | None = None, max_entries: int = _LOG_RING_BUFFER_MAX
    ) -> None:
        self._lock = threading.Lock()
        self._tls = threading.local()
        self._entries: collections.deque = collections.deque(maxlen=max_entries)
        self._redaction_sigs: collections.OrderedDict[int, bytes] = (
            collections.OrderedDict()
        )
        self._next_id: int = 0
        self._subscribers: set[queue.Queue] = set()
        self._file_handler: logging.handlers.RotatingFileHandler | None = None
        self._log_file: Path = log_file or (
            Path.home() / ".pai" / "logs" / "bridge.log"
        )
        self._init_file_handler()

    @property
    def log_file(self) -> Path:
        return self._log_file

    @property
    def _log_path(self) -> Path:
        return self._log_file

    @property
    def latest_seq(self) -> int:
        with self._lock:
            return self._next_id

    def configure_file(self, path: Path) -> None:
        self.configure_log_file(path)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._redaction_sigs.clear()

    def snapshot_redaction_signatures(self) -> dict[int, bytes]:
        with self._lock:
            return dict(self._redaction_sigs)

    def _is_safe_log_path(self, path: Path) -> bool:
        try:
            # Check is_symlink() without gating on exists() so dangling symlinks are also rejected.
            if path.is_symlink():
                return False
            if path.parent.is_symlink():
                return False
            return True
        except OSError:
            return False

    def _init_file_handler(self) -> None:
        if self._file_handler is not None:
            try:
                self._file_handler.close()
            except (OSError, ValueError):
                pass
            self._file_handler = None
        try:
            if not self._is_safe_log_path(self._log_file):
                return
            self._log_file.parent.mkdir(parents=True, exist_ok=True)
            if os.name != "nt":
                try:
                    if not self._log_file.parent.is_symlink():
                        dir_mode = self._log_file.parent.stat().st_mode
                        if (dir_mode & 0o077) != 0:
                            os.chmod(self._log_file.parent, 0o700)
                except OSError:
                    pass
            if not self._is_safe_log_path(self._log_file):
                return
            _harden_log_file(self._log_file)
            handler = _SecureRotatingFileHandler(
                str(self._log_file),
                maxBytes=_LOG_FILE_MAX_BYTES,
                backupCount=_LOG_FILE_BACKUP_COUNT,
                encoding="utf-8",
                delay=True,
            )
            handler.setFormatter(logging.Formatter("%(message)s"))
            self._file_handler = handler
        except Exception:
            self._file_handler = None

    def configure_log_file(self, path: Path) -> None:
        """Reconfigure rotating log file destination (used by tests)."""
        with self._lock:
            self._log_file = Path(path)
            self._init_file_handler()

    def record(
        self, message: str, level: str = "INFO", source: str = "bridge-server"
    ) -> dict[str, Any]:
        now = time.time()
        lt = time.localtime(now)
        ms = int((now - int(now)) * 1000)
        ts_display = f"{time.strftime('%H:%M:%S', lt)}.{ms:03d}"
        ts_iso = time.strftime("%Y-%m-%dT%H:%M:%S", lt) + f".{ms:03d}"
        norm_level = _normalize_log_level(level)
        raw_source = (source or "bridge-server").strip() or "bridge-server"
        raw_msg = str(message or "").rstrip("\r\n")

        # Redact before acquiring self._lock so provider key lookups cannot deadlock
        # or block concurrent writers, and guard against re-entrant debug logging.
        redaction_sig: bytes | None = None
        if getattr(self._tls, "in_redact", False):
            extra_secrets: list[str] | None = None
            clean_source = (
                redact_diagnostics_text(raw_source, extra_secrets=None).strip()
                or "bridge-server"
            )
            clean_msg = redact_diagnostics_text(raw_msg, extra_secrets=None)
        else:
            self._tls.in_redact = True
            try:
                if (
                    _collect_known_runtime_secrets
                    is _ORIG_COLLECT_KNOWN_RUNTIME_SECRETS
                    and _redaction_secrets_signature
                    is _ORIG_REDACTION_SECRETS_SIGNATURE
                    and redact_diagnostics_text is _ORIG_REDACT_DIAGNOSTICS_TEXT
                ):
                    state = _get_cached_runtime_redaction_state()
                    redaction_sig = state.signature
                    if raw_source == "bridge-server" and state.default_source_clean:
                        clean_source = "bridge-server"
                    else:
                        clean_source = (
                            _redact_diagnostics_text_with_sorted_secrets(
                                raw_source, state.sorted_all_secrets
                            ).strip()
                            or "bridge-server"
                        )
                    clean_msg = _redact_diagnostics_text_with_sorted_secrets(
                        raw_msg, state.sorted_all_secrets
                    )
                else:
                    extra_secrets = _collect_known_runtime_secrets()
                    redaction_sig = _redaction_secrets_signature(extra_secrets)
                    clean_source = (
                        redact_diagnostics_text(
                            raw_source, extra_secrets=extra_secrets
                        ).strip()
                        or "bridge-server"
                    )
                    clean_msg = redact_diagnostics_text(
                        raw_msg, extra_secrets=extra_secrets
                    )
            finally:
                self._tls.in_redact = False

        with self._lock:
            self._next_id += 1
            entry: dict[str, Any] = {
                "id": self._next_id,
                "seq": self._next_id,
                "ts": ts_display,
                "time": ts_display,
                "ts_iso": ts_iso,
                "epoch": round(now, 3),
                "level": norm_level,
                "source": clean_source,
                "message": clean_msg,
            }
            if (
                self._entries.maxlen is not None
                and len(self._entries) >= self._entries.maxlen
            ):
                evicted_id = self._entries[0].get("id")
                if isinstance(evicted_id, int):
                    self._redaction_sigs.pop(evicted_id, None)
            self._entries.append(entry)
            if redaction_sig is not None:
                self._redaction_sigs[self._next_id] = redaction_sig
                if self._entries.maxlen is not None:
                    while len(self._redaction_sigs) > self._entries.maxlen:
                        self._redaction_sigs.popitem(last=False)
            if self._file_handler is not None and self._is_safe_log_path(
                self._log_file
            ):
                try:
                    safe_file_msg = (
                        clean_msg.replace("\x00", "")
                        .replace("\r\n", "\\n")
                        .replace("\r", "\\r")
                        .replace("\n", "\\n")
                    )
                    line = f"[{ts_iso}] [{norm_level}] [{clean_source}] {safe_file_msg}"
                    rec = logging.LogRecord(
                        name="hugur.bridge",
                        level=logging.INFO,
                        pathname=__file__,
                        lineno=0,
                        msg=line,
                        args=(),
                        exc_info=None,
                    )
                    self._file_handler.emit(rec)
                except (OSError, ValueError):
                    self._file_handler = None
            subscribers = list(self._subscribers)

        for sub_q in subscribers:
            try:
                sub_q.put_nowait(entry)
            except queue.Full:
                try:
                    sub_q.get_nowait()
                    sub_q.put_nowait(entry)
                except (queue.Empty, queue.Full):
                    pass
        return entry

    def query(
        self,
        *,
        level: str = "",
        source: str = "",
        q: str = "",
        limit: int = 200,
        after_id: int = 0,
        since_seq: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        norm_lvl = (
            _normalize_log_level(level)
            if level and level.strip().upper() != "ALL"
            else ""
        )
        src_q = (source or "").strip().lower()
        text_q = (q or "").strip().lower()
        capped_limit = max(1, min(int(limit or 200), _LOG_RING_BUFFER_MAX))
        min_id = max(int(after_id or 0), int(since_seq or 0))

        with self._lock:
            snapshot = list(self._entries)
            total = len(snapshot)

        matched: list[dict[str, Any]] = []
        for entry in snapshot:
            if min_id and entry["id"] <= min_id:
                continue
            if norm_lvl and entry["level"] != norm_lvl:
                continue
            if src_q and src_q not in entry["source"].lower():
                continue
            if text_q:
                hay = f"{entry['level']} {entry['source']} {entry['message']}".lower()
                if text_q not in hay:
                    continue
            matched.append(entry)

        if len(matched) > capped_limit:
            matched = matched[-capped_limit:]
        return matched, total

    def subscribe(self) -> queue.Queue | None:
        with self._lock:
            if len(self._subscribers) >= _MAX_LOG_STREAM_CLIENTS:
                return None
            sub_q: queue.Queue = queue.Queue(maxsize=256)
            self._subscribers.add(sub_q)
            return sub_q

    def unsubscribe(self, sub_q: queue.Queue) -> None:
        with self._lock:
            self._subscribers.discard(sub_q)

    def active_subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def tail_log_file(self, max_bytes: int = _DIAGNOSTICS_LOG_TAIL_BYTES) -> str:
        with self._lock:
            if self._file_handler is not None:
                try:
                    self._file_handler.flush()
                except (OSError, ValueError):
                    pass
            log_path = self._log_file
            ring_snapshot = list(self._entries)

        if self._is_safe_log_path(log_path) and log_path.is_file():
            try:
                size = log_path.stat().st_size
                with log_path.open("rb") as fh:
                    if size > max_bytes:
                        fh.seek(size - max_bytes)
                    raw = fh.read(max_bytes)
                text = raw.decode("utf-8", errors="replace")
                if text.strip():
                    return text
            except OSError:
                pass

        return "\n".join(
            f"[{e['ts_iso']}] [{e['level']}] [{e['source']}] {e['message']}"
            for e in ring_snapshot
        )


class _BridgeLoggingHandler(logging.Handler):
    """Forwards Python logging records from _log into _BridgeLogStore."""

    def __init__(self, store: _BridgeLogStore) -> None:
        super().__init__(level=logging.DEBUG)
        self._store = store

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
            if record.exc_info and record.exc_info[1] is not None:
                msg = (
                    f"{msg} ({type(record.exc_info[1]).__name__}: {record.exc_info[1]})"
                )
            lvl = _normalize_log_level(record.levelname)
            src = record.name.split(".")[-1] if record.name else "bridge-server"
            if src in ("__main__", "bridge_server"):
                src = "bridge-server"
            self._store.record(msg, level=lvl, source=src)
        except Exception:
            self.handleError(record)
