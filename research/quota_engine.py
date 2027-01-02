"""4-Dimensional Quota Ledger & In-Flight Lease System for PAI Cloud AI.

Tracks RPM (Requests Per Minute), RPD (Requests Per Day), TPM (Tokens Per Minute),
and TPD (Tokens Per Day) to strictly keep PAI inside free-tier caps across all providers.
Also manages in-flight concurrency leases and escalating cooldown ladders upon 429/5xx errors.

The CLI, the desktop bridge and background agents share one ledger file. Every change
is a load-merge-prune-save transaction under a cross-process lock, so no process
overwrites what another one recorded.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from research.atomic_io import interprocess_lock
from research.credential_store import harden_secret_file, write_secret_file

COOLDOWN_LADDER_SECONDS = [30.0, 60.0, 300.0, 900.0, 1800.0]
MAX_LEASE_AGE_SECONDS = 120.0
RATE_WINDOW_SECONDS = 60.0
LOCK_TIMEOUT_SECONDS = 5.0
PID_LIVENESS_TTL_SECONDS = 0.5
_HEX16_RE = re.compile(r"^[0-9a-f]{16}$")

_StatSignature = tuple[str, int, int, int] | tuple[str, None]


def _get_quota_store_path(create_dir: bool = True) -> Path:
    cfg_dir = os.environ.get("PAI_CONFIG_DIR")
    base = Path(cfg_dir) if cfg_dir else Path.home() / ".pai"
    if create_dir:
        base.mkdir(parents=True, exist_ok=True)
    return base / "quota_ledger.json"


def _today_utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _is_owner_alive(pid: Any) -> bool:
    """Return False only if the process that took a lease is known to be gone."""
    # os.kill() would end the process on Windows, so a lease only expires by age there.
    if os.name == "nt" or not isinstance(pid, int) or pid <= 0:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (OSError, OverflowError):
        return True
    return True


class QuotaLedger:
    """Thread- and process-safe 4D Quota Accounting and Cooldown Manager."""

    _instance: QuotaLedger | None = None
    _singleton_lock = threading.Lock()

    @classmethod
    def get_instance(cls) -> QuotaLedger:
        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = QuotaLedger()
            return cls._instance

    def __init__(self, persistent: bool = True):
        self._lock = threading.Lock()
        self._persistent = persistent
        self._usage: dict[str, dict[str, Any]] = {}
        self._leases: dict[str, dict[str, Any]] = {}
        self._cooldowns: dict[
            str, dict[str, Any]
        ] = {}  # bucket -> {cooldown_until, ladder_idx}
        # Leases taken here, kept apart so that a request that outlives its lease is still counted
        self._own_leases: dict[str, dict[str, Any]] = {}
        # Changes not on disk yet, applied again on top of every load until a save succeeds
        self._pending: list[Callable[[], None]] = []
        self._recovered_at = 0.0  # when an unreadable ledger file was last replaced
        self._last_good = b"{}"  # the ledger as last read or saved here
        self._loaded_sig: _StatSignature | None = None
        self._last_load_needs_rewrite = False
        self._alive_pid_cache: dict[int, float] = {}
        if self._persistent:
            with self._lock:
                self._commit()

    def _hash_key(self, key: str) -> str:
        if not key:
            return "anonymous"
        return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]

    def _get_bucket(self, provider: str, key: str) -> str:
        return f"{provider.lower()}::{self._hash_key(key)}"

    @staticmethod
    def _is_valid_bucket(bucket: str) -> bool:
        if not isinstance(bucket, str) or "::" not in bucket:
            return False
        _, suffix = bucket.split("::", 1)
        return suffix == "anonymous" or bool(_HEX16_RE.match(suffix))

    @staticmethod
    def _stat_signature(path: Path) -> tuple[_StatSignature, os.stat_result | None]:
        try:
            st = os.stat(path)
        except FileNotFoundError:
            return (str(path), None), None
        return (str(path), st.st_mtime_ns, st.st_size, st.st_ino), st

    def _load_state(self, *, force_reload: bool = False) -> bool:
        """Replace the state in memory with the file's. Returns True if the file needs a rewrite."""
        p = _get_quota_store_path(create_dir=False)
        sig, st = self._stat_signature(p)
        if (
            not force_reload
            and not self._pending
            and not self._last_load_needs_rewrite
            and self._loaded_sig is not None
            and sig == self._loaded_sig
        ):
            return False

        if st is None:
            text = b"{}"
        else:
            if os.name != "nt" and (st.st_mode & 0o077) != 0:
                harden_secret_file(p)
            try:
                text = p.read_bytes()
            except FileNotFoundError:
                sig = (str(p), None)
                text = b"{}"

        try:
            pruned = self._parse_state(text)
        except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
            # Unknown usage must not read as no usage: go on from what this process
            # last saw, and let nothing through until a full rate window has passed.
            self._parse_state(self._last_good)
            self._recovered_at = time.time()
            self._loaded_sig = None
            self._last_load_needs_rewrite = True
            return True

        self._last_good = text
        if pruned or self._pending:
            self._loaded_sig = None
            self._last_load_needs_rewrite = pruned
        else:
            self._loaded_sig = sig
            self._last_load_needs_rewrite = False
        return pruned

    def _parse_state(self, text: bytes) -> bool:
        """Read a ledger. Returns True if it held entries that are not allowed on disk."""
        data = json.loads(text)
        usage, cooldowns, leases = (
            {k: dict(v) for k, v in data.get(section, {}).items()}
            for section in ("usage", "cooldowns", "leases")
        )
        recovered_at = float(data.get("recovered_at", 0.0))
        self._check_numbers(usage, cooldowns, leases)

        self._usage = {k: v for k, v in usage.items() if self._is_valid_bucket(k)}
        self._cooldowns = {
            k: v for k, v in cooldowns.items() if self._is_valid_bucket(k)
        }
        self._leases = {
            k: v for k, v in leases.items() if self._is_valid_bucket(v["bucket"])
        }
        self._recovered_at = recovered_at
        kept = len(self._usage) + len(self._cooldowns) + len(self._leases)
        return kept != len(usage) + len(cooldowns) + len(leases)

    @staticmethod
    def _check_numbers(
        usage: dict[str, dict[str, Any]],
        cooldowns: dict[str, dict[str, Any]],
        leases: dict[str, dict[str, Any]],
    ) -> None:
        """Raise if a value that the accounting computes with is not a finite number."""
        numbers: list[Any] = []
        for u in usage.values():
            numbers += [u.get("daily_requests", 0), u.get("daily_tokens", 0)]
            numbers += u.get("req_minute", [])
            for t, cnt in u.get("tokens_minute", []):
                numbers += [t, cnt]
        for c in cooldowns.values():
            numbers += [c.get("cooldown_until", 0), c.get("ladder_idx", 0)]
        for lease in leases.values():
            numbers += [lease["created_at"], lease["estimated_tokens"]]
        if not all(math.isfinite(n) for n in numbers):
            raise ValueError("not a finite number")

    def _is_lease_owner_alive(self, pid: Any, now_mono: float) -> bool:
        """Check lease owner liveness with a short monotonic TTL cache for live PIDs."""
        if (
            os.name == "nt"
            or isinstance(pid, bool)
            or not isinstance(pid, int)
            or pid <= 0
        ):
            return True
        cached_until = self._alive_pid_cache.get(pid)
        if cached_until is not None and now_mono < cached_until:
            return True
        alive = _is_owner_alive(pid)
        if alive:
            self._alive_pid_cache[pid] = now_mono + PID_LIVENESS_TTL_SECONDS
        else:
            self._alive_pid_cache.pop(pid, None)
        return alive

    def _prune(self) -> None:
        """Drop what no longer counts: old window entries, past days, ended cooldowns, stale leases."""
        now = time.time()
        today_utc = _today_utc()
        rate_cutoff = now - RATE_WINDOW_SECONDS
        for u in self._usage.values():
            if u.get("daily_date") != today_utc:
                u["daily_date"] = today_utc
                u["daily_requests"] = 0
                u["daily_tokens"] = 0
            req_minute = u.get("req_minute")
            if req_minute:
                u["req_minute"] = [t for t in req_minute if t > rate_cutoff]
            else:
                u["req_minute"] = []
            tokens_minute = u.get("tokens_minute")
            if tokens_minute:
                u["tokens_minute"] = [
                    (t, cnt) for (t, cnt) in tokens_minute if t > rate_cutoff
                ]
            else:
                u["tokens_minute"] = []
        if self._cooldowns:
            self._cooldowns = {
                k: c
                for k, c in self._cooldowns.items()
                if c.get("cooldown_until", 0) > now
            }
        if self._leases:
            now_mono = time.monotonic()
            lease_cutoff = now - MAX_LEASE_AGE_SECONDS
            self._leases = {
                lid: lease
                for lid, lease in self._leases.items()
                if lease["created_at"] >= lease_cutoff
                and self._is_lease_owner_alive(lease.get("pid"), now_mono)
            }
            if len(self._alive_pid_cache) > 64:
                self._alive_pid_cache = {
                    pid: exp
                    for pid, exp in self._alive_pid_cache.items()
                    if exp > now_mono
                }

    def _refresh(self, *, force_reload: bool = False) -> bool:
        """Bring the state in memory up to date with the file, plus what is still pending."""
        needs_rewrite = (
            self._load_state(force_reload=force_reload) if self._persistent else False
        )
        self._prune()
        for change in self._pending:
            change()
        return needs_rewrite

    def _read(self) -> bool:
        """Refresh without the lock, since the file is only ever replaced whole.

        Returns True if the file still has to be written.
        """
        try:
            return self._refresh() or bool(self._pending)
        except OSError:
            self._loaded_sig = None
            self._prune()
            return True

    def _commit(self, change: Callable[[], None] | None = None) -> bool:
        """Apply `change` as one transaction. If it cannot be saved it stays pending."""
        if change is not None:
            self._pending.append(change)
        if not self._persistent:
            self._refresh()
            self._pending.clear()
            return True
        try:
            p = _get_quota_store_path()
            lock_path = p.parent / f".{p.name}.lock"
            with interprocess_lock(lock_path, timeout=LOCK_TIMEOUT_SECONDS):
                needs_rewrite = self._refresh(force_reload=True)
                if self._pending or needs_rewrite:
                    self._save_state(p)
        except OSError:
            if change is not None:
                self._read()
            return False
        self._pending.clear()
        return True

    def _save_state(self, path: Path) -> None:
        payload = {
            "usage": self._usage,
            "cooldowns": self._cooldowns,
            "leases": self._leases,
            "recovered_at": self._recovered_at,
            "last_saved": time.time(),
        }
        text = json.dumps(payload, indent=2)
        write_secret_file(path, text)
        self._last_good = text.encode("utf-8")
        try:
            sig, _ = self._stat_signature(path)
            self._loaded_sig = sig
            self._last_load_needs_rewrite = False
        except OSError:
            self._loaded_sig = None

    def get_cooldown_remaining(self, provider: str, key: str) -> float:
        """Returns seconds remaining in cooldown, or 0.0 if healthy."""
        bucket = self._get_bucket(provider, key)
        with self._lock:
            self._read()
            entry = self._cooldowns.get(bucket)
            if not entry:
                return 0.0
            return round(max(entry.get("cooldown_until", 0.0) - time.time(), 0.0), 1)

    def is_available(
        self,
        provider: str,
        key: str,
        rpm_cap: int = 30,
        rpd_cap: int = 10000,
        tpm_cap: int = 100000,
        tpd_cap: int = 2000000,
    ) -> tuple[bool, str]:
        """Check if provider+key is currently eligible to receive requests."""
        bucket = self._get_bucket(provider, key)
        with self._lock:
            # 1. Ledger Check: usage that cannot be recorded or is unknown lets nothing through
            if self._read() and not self._commit():
                return False, "Quota ledger file cannot be updated"
            now = time.time()
            rem = self._recovered_at + RATE_WINDOW_SECONDS - now
            if rem > 0:
                return (
                    False,
                    f"Quota ledger was unreadable and restarted ({math.ceil(rem)}s until its rate window is known)",
                )

            # 2. Cooldown Check
            cool = self._cooldowns.get(bucket)
            if cool:
                rem = cool.get("cooldown_until", 0.0) - now
                return (
                    False,
                    f"Provider '{provider}' key is in cooldown ({int(rem)}s remaining after 429/5xx error)",
                )

            # 3. In-flight leases, of every process
            leases = [v for v in self._leases.values() if v["bucket"] == bucket]
            active_lease_count = len(leases)
            active_lease_tokens = sum(v["estimated_tokens"] for v in leases)

            # 4. Usage Accounting
            b_usage = self._bucket_usage(bucket)
            curr_rpm = len(b_usage["req_minute"]) + active_lease_count
            curr_tpm = (
                sum(cnt for (_, cnt) in b_usage["tokens_minute"]) + active_lease_tokens
            )
            curr_rpd = b_usage.get("daily_requests", 0) + active_lease_count
            curr_tpd = b_usage.get("daily_tokens", 0) + active_lease_tokens

            if rpm_cap > 0 and curr_rpm >= rpm_cap:
                return False, f"RPM cap reached ({curr_rpm}/{rpm_cap} req/min)"
            if rpd_cap > 0 and curr_rpd >= rpd_cap:
                return False, f"RPD daily cap reached ({curr_rpd}/{rpd_cap} req/day)"
            if tpm_cap > 0 and curr_tpm >= tpm_cap:
                return False, f"TPM cap reached ({curr_tpm}/{tpm_cap} tok/min)"
            if tpd_cap > 0 and curr_tpd >= tpd_cap:
                return False, f"TPD daily cap reached ({curr_tpd}/{tpd_cap} tok/day)"

            return True, "READY"

    def _bucket_usage(self, bucket: str) -> dict[str, Any]:
        usage = self._usage.setdefault(bucket, {})
        usage.setdefault("req_minute", [])
        usage.setdefault("tokens_minute", [])
        usage.setdefault("daily_date", _today_utc())
        usage.setdefault("daily_requests", 0)
        usage.setdefault("daily_tokens", 0)
        return usage

    def acquire_lease(
        self, provider: str, key: str, estimated_tokens: int = 500
    ) -> str:
        """Acquire in-flight lease to prevent concurrency collisions."""
        bucket = self._get_bucket(provider, key)
        lease_id = str(uuid.uuid4())
        lease = {
            "bucket": bucket,
            "provider": provider,
            "pid": os.getpid(),
            "created_at": time.time(),
            "estimated_tokens": estimated_tokens,
        }

        def add() -> None:
            self._leases[lease_id] = lease

        with self._lock:
            self._own_leases[lease_id] = lease
            self._commit(add)
        return lease_id

    def release_lease(
        self,
        lease_id: str,
        success: bool = True,
        status_code: int = 200,
        actual_tokens: int = 0,
        retry_after: float | None = None,
    ) -> None:
        """Release an in-flight lease and record actual usage or trigger cooldown."""
        now = time.time()

        with self._lock:
            lease = self._own_leases.pop(lease_id, None)
            if not lease:
                return
            bucket = lease["bucket"]

            def settle() -> None:
                self._leases.pop(lease_id, None)
                if success:
                    # Reset cooldown ladder on success
                    self._cooldowns.pop(bucket, None)

                    # Record real usage
                    toks = max(actual_tokens, lease["estimated_tokens"])
                    b_usage = self._bucket_usage(bucket)
                    b_usage["req_minute"].append(now)
                    b_usage["tokens_minute"].append((now, toks))
                    b_usage["daily_requests"] += 1
                    b_usage["daily_tokens"] += toks
                elif status_code == 429:
                    # Failure handling: Only true 429 (rate limits) trigger key cooldown.
                    # 503 (model capacity spikes/preview busy) must not bench the entire API key.
                    self._apply_cooldown_ladder(bucket, now, retry_after)

            self._commit(settle)

    def record_failure(
        self,
        provider: str,
        key: str,
        status_code: int = 429,
        retry_after: float | None = None,
    ) -> float:
        """Explicitly record rate limit / failure and bench the key."""
        bucket = self._get_bucket(provider, key)
        now = time.time()
        duration = 0.0

        def bench() -> None:
            nonlocal duration
            duration = self._apply_cooldown_ladder(bucket, now, retry_after)

        with self._lock:
            self._commit(bench)
            return duration

    def _apply_cooldown_ladder(
        self, bucket: str, now: float, retry_after: float | None = None
    ) -> float:
        if retry_after and retry_after > 0:
            duration = min(retry_after, 3600.0)
            ladder_idx = 0
        else:
            curr = self._cooldowns.get(bucket, {})
            ladder_idx = curr.get("ladder_idx", 0)
            duration = COOLDOWN_LADDER_SECONDS[
                min(ladder_idx, len(COOLDOWN_LADDER_SECONDS) - 1)
            ]
            ladder_idx += 1

        self._cooldowns[bucket] = {
            "cooldown_until": now + duration,
            "ladder_idx": ladder_idx,
            "set_at": now,
        }
        return duration

    def get_provider_status(self, provider: str, keys: list[str]) -> dict[str, Any]:
        """Return combined quota and health status for a provider across its keys."""
        now = time.time()
        total_daily_reqs = 0
        total_daily_toks = 0
        healthy_keys = 0
        cooled_keys = 0

        with self._lock:
            self._read()
            for k in keys or [""]:
                bucket = self._get_bucket(provider, k)
                cool = self._cooldowns.get(bucket)
                if cool and cool.get("cooldown_until", 0) > now:
                    cooled_keys += 1
                else:
                    healthy_keys += 1

                u = self._usage.get(bucket, {})
                total_daily_reqs += u.get("daily_requests", 0)
                total_daily_toks += u.get("daily_tokens", 0)

        status_str = "READY"
        if healthy_keys == 0 and cooled_keys > 0:
            status_str = "ALL_KEYS_COOLED_DOWN"
        elif healthy_keys > 0 and cooled_keys > 0:
            status_str = "PARTIAL_COOLDOWN"

        return {
            "status": status_str,
            "healthy_keys": healthy_keys,
            "cooldown_keys": cooled_keys,
            "daily_requests": total_daily_reqs,
            "daily_tokens": total_daily_toks,
        }
