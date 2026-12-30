"""Shadow differential telemetry, logging, and quota evaluation for ``research.pai_core_bridge``."""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

from research._bridge_pkg.worker import _env_first, get_core_binary_hash

logger = logging.getLogger("pai.core_bridge")

_DISCREPANCY_LOG_PATH_CACHE: dict[tuple[str | None, str | None, str], Path] = {}


def _invalidate_discrepancy_log_path_cache() -> None:
    """Clears the cached shadow discrepancy log path resolution."""
    _DISCREPANCY_LOG_PATH_CACHE.clear()


_SHADOW_DISCREPANCIES: list[dict[str, Any]] = []
_SHADOW_COMPARISONS_COUNT: int = 0
_LOG_WRITE_FAILURES_COUNT: int = 0


_CURRENT_TELEMETRY_SOURCE: str = "unknown"

# Calibrated evaluation window quotas (Findings AN & AQ)
REQUIRED_CLI_OP_QUOTAS: dict[str, int] = {
    "ingest_file": 250,
    "ingest_folder": 100,
    "verify_verdict_frame": 25,
}
REQUIRED_DISTINCT_INPUTS: dict[str, int] = {
    "ingest_file": 50,
    "ingest_folder": 20,
}
REQUIRED_DISTINCT_CLI_INPUTS: dict[str, int] = REQUIRED_DISTINCT_INPUTS
REQUIRED_TOTAL_CLI_COMPARISONS: int = 1000
REQUIRED_WINDOW_SECONDS: float = 7.0 * 86400.0  # 604,800 seconds (7 full days)


def set_telemetry_source(source: str) -> None:
    """Sets the current telemetry source tag ('cli', 'doctor', 'runner', 'test', 'unknown')."""
    global _CURRENT_TELEMETRY_SOURCE
    _CURRENT_TELEMETRY_SOURCE = source


def get_telemetry_source() -> str:
    """Returns the active telemetry source, prioritizing PAI_TELEMETRY_SOURCE env var."""
    return os.environ.get("PAI_TELEMETRY_SOURCE") or _CURRENT_TELEMETRY_SOURCE


_CURRENT_TELEMETRY_DRIVER: bool = False


def set_telemetry_driver(is_driver: bool) -> None:
    """Sets whether the current execution is tagged as an automated driver run (Finding AP)."""
    global _CURRENT_TELEMETRY_DRIVER
    _CURRENT_TELEMETRY_DRIVER = bool(is_driver)


def is_telemetry_driver() -> bool:
    """Returns True if the current execution is driven by the automated workload driver."""
    env_val = os.environ.get("PAI_TELEMETRY_DRIVER")
    if env_val is not None:
        return env_val.lower() in ("1", "true", "yes")
    return _CURRENT_TELEMETRY_DRIVER


def _get_discrepancy_log_path() -> Path:

    override = os.environ.get("PAI_SHADOW_LOG")

    pai_dir_env = os.environ.get("PAI_DIR")

    home_dir = Path.home()

    cache_key = (override, pai_dir_env, str(home_dir))

    cached = _DISCREPANCY_LOG_PATH_CACHE.get(cache_key)

    if cached is not None and (override or pai_dir_env or cached.parent.is_dir()):
        return cached

    if override:
        resolved = Path(override)

    elif pai_dir_env:
        resolved = Path(pai_dir_env) / "shadow_discrepancies.jsonl"

    else:
        pai_dir = home_dir / ".pai"

        try:
            pai_dir.mkdir(parents=True, exist_ok=True)

            probe = pai_dir / ".probe_write"

            with open(probe, "w", encoding="utf-8") as f:
                f.write("ok")

            if probe.exists():
                probe.unlink()

            resolved = pai_dir / "shadow_discrepancies.jsonl"

        except OSError:
            import tempfile

            temp_pai = Path(tempfile.gettempdir()) / "pai"

            temp_pai.mkdir(parents=True, exist_ok=True)

            resolved = temp_pai / "shadow_discrepancies.jsonl"

    _DISCREPANCY_LOG_PATH_CACHE[cache_key] = resolved

    return resolved


def _get_write_failure_marker_paths(log_path: Path | None = None) -> list[Path]:
    """

    Returns candidate paths for the durable shadow write-failure marker file (Findings AL & AO).

    Derives marker filename from the active log path's resolved hash so that different logs

    (e.g., test suites vs host dogfood window) never share or delete each other's marker files.

    """

    import tempfile

    if log_path is None:
        log_path = _get_discrepancy_log_path()

    try:
        resolved_log = log_path.resolve()

    except Exception:
        resolved_log = log_path

    log_hash = hashlib.sha256(str(resolved_log).encode("utf-8")).hexdigest()[:16]

    marker_name = f"shadow_log_write_failure_{log_hash}.marker"

    candidates: list[Path] = []

    custom = os.environ.get("PAI_SHADOW_MARKER")

    if custom:
        candidates.append(Path(custom))

    try:
        candidates.append(resolved_log.parent / marker_name)

    except (OSError, RuntimeError, ValueError) as exc:
        logger.debug("Skipping log-parent write-failure marker path: %s", exc)

    try:
        candidates.append(Path(tempfile.gettempdir()) / f"hugur_{marker_name}")

        candidates.append(Path(tempfile.gettempdir()) / f"pai_{marker_name}")

    except (OSError, RuntimeError, ValueError) as exc:
        logger.debug("Skipping tempdir write-failure marker paths: %s", exc)

    try:
        dir_env = _env_first("HUGUR_DIR", "PAI_DIR")

        state_dir = Path(dir_env) if dir_env else Path.home() / ".hugur"

        candidates.append(state_dir / marker_name)

        if not dir_env:
            candidates.append(Path.home() / ".pai" / marker_name)

    except (OSError, RuntimeError, ValueError) as exc:
        logger.debug("Skipping state-dir write-failure marker paths: %s", exc)

    dedup: list[Path] = []

    seen = set()

    for p in candidates:
        try:
            res = p.resolve()

            if res not in seen:
                seen.add(res)

                dedup.append(p)

        except Exception:
            if p not in dedup:
                dedup.append(p)

    return dedup


def _record_durable_write_failure(
    op: str, record_type: str, exc: Exception, source: str
) -> None:
    """

    Persists a durable write failure marker across processes upon disk write errors (Finding AL).

    Prints a single diagnostic line to sys.stderr and writes JSONL marker entries to durable paths.

    """

    global _LOG_WRITE_FAILURES_COUNT

    _LOG_WRITE_FAILURES_COUNT += 1

    msg = f"CRITICAL: Failed to write shadow telemetry record ({exc}); durable write-failure marker recorded.\n"

    with contextlib.suppress(OSError, ValueError):
        sys.stderr.write(msg)

        sys.stderr.flush()

    entry = {
        "timestamp": time.time(),
        "op": op,
        "type": record_type,
        "error": str(exc),
        "source": source,
    }

    line = json.dumps(entry, ensure_ascii=False) + "\n"

    for marker_path in _get_write_failure_marker_paths():
        try:
            marker_path.parent.mkdir(parents=True, exist_ok=True)

            with open(marker_path, "a", encoding="utf-8") as f:
                f.write(line)

        except OSError as marker_exc:
            logger.warning(
                "Failed to write durable shadow write-failure marker %s: %s",
                marker_path,
                marker_exc,
            )


def record_shadow_comparison(op: str, **extra: Any) -> None:
    """Records that a shadow comparison was executed."""
    global _SHADOW_COMPARISONS_COUNT
    _SHADOW_COMPARISONS_COUNT += 1
    src = extra.pop("source", None) or get_telemetry_source()
    if "driver" not in extra and is_telemetry_driver():
        extra["driver"] = True
    if "binary_hash" not in extra:
        bin_h = get_core_binary_hash()
        if bin_h:
            extra["binary_hash"] = bin_h
    rec = {
        "timestamp": time.time(),
        "type": "comparison",
        "op": op,
        "source": src,
        **extra,
    }
    try:
        log_file = _get_discrepancy_log_path()
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError as e:
        _invalidate_discrepancy_log_path_cache()
        _record_durable_write_failure(op, "comparison", e, source=src)
        logger.warning("Failed to persist shadow comparison to file: %s", e)
    except Exception as e:
        _record_durable_write_failure(op, "comparison", e, source=src)
        logger.warning("Failed to persist shadow comparison to file: %s", e)


_DISCREPANCY_WARNING_EMITTED = False


def reset_discrepancy_warning() -> None:
    """Resets the single-warning gate for session/tests."""
    global _DISCREPANCY_WARNING_EMITTED
    _DISCREPANCY_WARNING_EMITTED = False


def record_shadow_discrepancy(op: str, detail: str, **extra: Any) -> None:
    """Records a shadow discrepancy for visibility in run reports and pai doctor."""
    global _DISCREPANCY_WARNING_EMITTED
    if not _DISCREPANCY_WARNING_EMITTED:
        _DISCREPANCY_WARNING_EMITTED = True
        sys.stderr.write(
            f"WARNING: Shadow evaluation discrepancy detected in op '{op}'. "
            "Falling back to safe authoritative outcome (Python reference / fail-closed deny).\n"
        )
        sys.stderr.flush()

    src = extra.pop("source", None) or get_telemetry_source()
    if "binary_hash" not in extra:
        bin_h = get_core_binary_hash()
        if bin_h:
            extra["binary_hash"] = bin_h
    rec = {
        "timestamp": time.time(),
        "type": "discrepancy",
        "op": op,
        "detail": detail,
        "source": src,
        **extra,
    }
    _SHADOW_DISCREPANCIES.append(rec)
    try:
        log_file = _get_discrepancy_log_path()
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError as e:
        _invalidate_discrepancy_log_path_cache()
        _record_durable_write_failure(op, "discrepancy", e, source=src)
        logger.warning("Failed to persist shadow discrepancy to file: %s", e)
    except Exception as e:
        _record_durable_write_failure(op, "discrepancy", e, source=src)
        logger.warning("Failed to persist shadow discrepancy to file: %s", e)
    logger.warning("[SHADOW DISCREPANCY] op=%s source=%s: %s", op, src, detail)


def get_shadow_stats() -> tuple[int, int, list[dict[str, Any]]]:
    """

    Returns (comparisons_count, discrepancies_count, list_of_discrepancies).

    """

    comparisons = 0

    discrepancies: list[dict[str, Any]] = []

    try:
        log_file = _get_discrepancy_log_path()

        if log_file.exists() and log_file.is_file():
            with open(log_file, encoding="utf-8") as f:
                for raw_line in f:
                    line = raw_line.strip()

                    if line:
                        try:
                            obj = json.loads(line)

                            if (
                                isinstance(obj, dict)
                                and obj.get("type") == "comparison"
                            ):
                                comparisons += 1

                            elif isinstance(obj, dict):
                                discrepancies.append(obj)

                            else:
                                discrepancies.append({"corrupted": line})

                        except Exception:
                            discrepancies.append({"corrupted": line})

    except Exception as e:
        logger.warning("Failed to read shadow discrepancies log: %s", e)

    # Incorporate durable write failure markers as discrepancies (Finding AL)

    marker_discrepancies: list[dict[str, Any]] = []

    for marker_path in _get_write_failure_marker_paths():
        try:
            if marker_path.exists() and marker_path.is_file():
                with open(marker_path, encoding="utf-8") as f:
                    for raw_line in f:
                        line = raw_line.strip()

                        if line:
                            try:
                                obj = json.loads(line)

                                obj["discrepancy_type"] = "log_write_failure"

                                if obj not in marker_discrepancies:
                                    marker_discrepancies.append(obj)

                            except (json.JSONDecodeError, TypeError, ValueError) as exc:
                                logger.warning(
                                    "Failed to parse write-failure marker entry in %s: %s",
                                    marker_path,
                                    exc,
                                )

        except OSError as exc:
            logger.warning(
                "Failed to read durable write-failure marker %s: %s",
                marker_path,
                exc,
            )

    if marker_discrepancies:
        discrepancies.extend(marker_discrepancies)

    if not discrepancies and _SHADOW_DISCREPANCIES:
        discrepancies = list(_SHADOW_DISCREPANCIES)

    if comparisons == 0 and _SHADOW_COMPARISONS_COUNT > 0:
        comparisons = _SHADOW_COMPARISONS_COUNT

    return comparisons, len(discrepancies), discrepancies


def get_shadow_discrepancies() -> list[dict[str, Any]]:
    """Returns all recorded shadow discrepancies from the persistent log file."""
    _, _, disc = get_shadow_stats()
    return disc


def get_shadow_discrepancy_count() -> int:
    """Returns the total number of recorded shadow discrepancies."""
    _, count, _ = get_shadow_stats()
    return count


def _format_iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def get_shadow_telemetry_summary() -> dict[str, Any]:
    """

    Returns aggregated shadow telemetry summary:

    - total_comparisons

    - total_discrepancies

    - corrupt_lines

    - cli_comparisons

    - cli_discrepancies

    - first_comparison_timestamp / first_comparison_iso

    - last_comparison_timestamp / last_comparison_iso

    - first_cli_comparison_timestamp / first_cli_comparison_iso

    - last_cli_comparison_timestamp / last_cli_comparison_iso

    - window_started

    - window_active

    - operations: mapping of op name to comparisons, discrepancies, first/last comparison ISO timestamps.

    - cli_operations: mapping of op name to comparisons, discrepancies, first/last comparison ISO timestamps for source='cli'.

    - sources: mapping of source name to comparisons and discrepancies.

    """

    total_comparisons = 0

    total_discrepancies = 0

    corrupt_lines = 0

    first_ts: float | None = None

    last_ts: float | None = None

    first_cli_ts: float | None = None

    last_cli_ts: float | None = None

    cli_comparisons = 0

    cli_discrepancies = 0

    driver_comparisons = 0

    distinct_digests: set[str] = set()

    distinct_inputs_by_op: dict[str, set[str]] = {}

    binary_hashes: set[str] = set()

    ops: dict[str, dict[str, Any]] = {}

    cli_ops: dict[str, dict[str, Any]] = {}

    sources: dict[str, dict[str, int]] = {}

    def _ensure_op(
        target_dict: dict[str, dict[str, Any]], op_name: str
    ) -> dict[str, Any]:

        if op_name not in target_dict:
            target_dict[op_name] = {
                "comparisons": 0,
                "discrepancies": 0,
                "first_comparison_timestamp": None,
                "first_comparison_iso": None,
                "last_comparison_timestamp": None,
                "last_comparison_iso": None,
            }

        return target_dict[op_name]

    def _ensure_source(src_name: str) -> dict[str, int]:

        if src_name not in sources:
            sources[src_name] = {"comparisons": 0, "discrepancies": 0}

        return sources[src_name]

    try:
        log_file = _get_discrepancy_log_path()

        if log_file.exists() and log_file.is_file():
            with open(log_file, encoding="utf-8") as f:
                for raw_line in f:
                    line = raw_line.strip()

                    if not line:
                        continue

                    try:
                        obj = json.loads(line)

                    except Exception:
                        corrupt_lines += 1

                        total_discrepancies += 1

                        cli_discrepancies += 1

                        continue

                    if not isinstance(obj, dict):
                        corrupt_lines += 1

                        total_discrepancies += 1

                        cli_discrepancies += 1

                        continue

                    entry_type = obj.get("type")

                    op_name = str(obj.get("op") or "unknown")

                    source_name = str(obj.get("source") or "unknown")

                    ts = obj.get("timestamp")

                    if isinstance(ts, (int, float)):
                        if first_ts is None or ts < first_ts:
                            first_ts = ts

                        if last_ts is None or ts > last_ts:
                            last_ts = ts

                        if source_name == "cli":
                            if first_cli_ts is None or ts < first_cli_ts:
                                first_cli_ts = ts

                            if last_cli_ts is None or ts > last_cli_ts:
                                last_cli_ts = ts

                    op_rec = _ensure_op(ops, op_name)

                    src_rec = _ensure_source(source_name)

                    cli_op_rec = (
                        _ensure_op(cli_ops, op_name) if source_name == "cli" else None
                    )

                    bh = obj.get("binary_hash")

                    if bh and isinstance(bh, str):
                        binary_hashes.add(bh)

                    if entry_type == "comparison":
                        total_comparisons += 1

                        op_rec["comparisons"] += 1

                        src_rec["comparisons"] += 1

                        if source_name == "cli":
                            cli_comparisons += 1

                            if obj.get("driver") is True:
                                driver_comparisons += 1

                            cd = obj.get("content_digest")

                            if cd and isinstance(cd, str):
                                distinct_digests.add(cd)

                                distinct_inputs_by_op.setdefault(op_name, set()).add(cd)

                            if cli_op_rec is not None:
                                cli_op_rec["comparisons"] += 1

                        if isinstance(ts, (int, float)):
                            if (
                                op_rec["first_comparison_timestamp"] is None
                                or ts < op_rec["first_comparison_timestamp"]
                            ):
                                op_rec["first_comparison_timestamp"] = ts

                                op_rec["first_comparison_iso"] = _format_iso(ts)

                            if (
                                op_rec["last_comparison_timestamp"] is None
                                or ts > op_rec["last_comparison_timestamp"]
                            ):
                                op_rec["last_comparison_timestamp"] = ts

                                op_rec["last_comparison_iso"] = _format_iso(ts)

                            if source_name == "cli" and cli_op_rec is not None:
                                if (
                                    cli_op_rec["first_comparison_timestamp"] is None
                                    or ts < cli_op_rec["first_comparison_timestamp"]
                                ):
                                    cli_op_rec["first_comparison_timestamp"] = ts

                                    cli_op_rec["first_comparison_iso"] = _format_iso(ts)

                                if (
                                    cli_op_rec["last_comparison_timestamp"] is None
                                    or ts > cli_op_rec["last_comparison_timestamp"]
                                ):
                                    cli_op_rec["last_comparison_timestamp"] = ts

                                    cli_op_rec["last_comparison_iso"] = _format_iso(ts)

                    elif entry_type == "discrepancy":
                        total_discrepancies += 1

                        op_rec["discrepancies"] += 1

                        src_rec["discrepancies"] += 1

                        if source_name == "cli":
                            cli_discrepancies += 1

                            if cli_op_rec is not None:
                                cli_op_rec["discrepancies"] += 1

                    else:
                        total_discrepancies += 1

                        op_rec["discrepancies"] += 1

                        src_rec["discrepancies"] += 1

                        if source_name == "cli":
                            cli_discrepancies += 1

                            if cli_op_rec is not None:
                                cli_op_rec["discrepancies"] += 1

    except Exception as e:
        logger.warning("Failed to parse shadow telemetry summary: %s", e)

    if total_comparisons == 0 and _SHADOW_COMPARISONS_COUNT > 0:
        total_comparisons = _SHADOW_COMPARISONS_COUNT

        total_discrepancies = len(_SHADOW_DISCREPANCIES)

        if get_telemetry_source() == "cli":
            cli_comparisons = total_comparisons

            cli_discrepancies = total_discrepancies

        curr_bh = get_core_binary_hash()

        if curr_bh:
            binary_hashes.add(curr_bh)

    # Check durable write failure markers on disk (Findings AL & AO)

    durable_failures = 0

    first_marker_path: str | None = None

    first_marker_entry: dict[str, Any] | None = None

    for marker_path in _get_write_failure_marker_paths():
        try:
            if marker_path.exists() and marker_path.is_file():
                with open(marker_path, encoding="utf-8") as f:
                    cnt = 0

                    for line in f:
                        line_s = line.strip()

                        if line_s:
                            cnt += 1

                            if first_marker_entry is None:
                                try:
                                    first_marker_entry = json.loads(line_s)

                                    first_marker_path = str(marker_path)

                                except Exception:
                                    first_marker_entry = {"corrupt": line_s}

                                    first_marker_path = str(marker_path)

                    durable_failures = max(durable_failures, cnt if cnt > 0 else 1)

        except OSError as exc:
            logger.warning(
                "Failed to inspect durable write-failure marker %s: %s",
                marker_path,
                exc,
            )

    total_write_failures = max(_LOG_WRITE_FAILURES_COUNT, durable_failures)

    if total_write_failures > 0:
        total_discrepancies += total_write_failures

        cli_discrepancies += total_write_failures

    cli_span_seconds = 0.0

    if first_cli_ts is not None and last_cli_ts is not None:
        cli_span_seconds = max(0.0, last_cli_ts - first_cli_ts)

    binary_rebuild_detected = bool(len(binary_hashes) > 1)

    window_started = bool(cli_comparisons > 0)

    window_active = bool(
        window_started
        and cli_discrepancies == 0
        and corrupt_lines == 0
        and total_write_failures == 0
        and not binary_rebuild_detected
    )

    volume_met = bool(
        cli_comparisons >= REQUIRED_TOTAL_CLI_COMPARISONS
        and all(
            cli_ops.get(op, {}).get("comparisons", 0) >= req_min
            for op, req_min in REQUIRED_CLI_OP_QUOTAS.items()
        )
    )

    distinct_inputs_met = all(
        len(distinct_inputs_by_op.get(op, set())) >= req_distinct
        for op, req_distinct in REQUIRED_DISTINCT_INPUTS.items()
    )

    quotas_met = bool(volume_met and distinct_inputs_met)

    span_met = bool(cli_span_seconds >= REQUIRED_WINDOW_SECONDS)

    window_complete = bool(window_active and quotas_met and span_met)

    return {
        "total_comparisons": total_comparisons,
        "total_discrepancies": total_discrepancies,
        "corrupt_lines": corrupt_lines,
        "log_write_failures": total_write_failures,
        "write_failure_marker_path": first_marker_path,
        "write_failure_first_entry": first_marker_entry,
        "cli_comparisons": cli_comparisons,
        "cli_discrepancies": cli_discrepancies,
        "driver_comparisons": driver_comparisons,
        "manual_comparisons": max(0, cli_comparisons - driver_comparisons),
        "distinct_content_digests_count": len(distinct_digests),
        "distinct_inputs_by_op": {
            op: len(s) for op, s in distinct_inputs_by_op.items()
        },
        "first_comparison_timestamp": first_ts,
        "first_comparison_iso": _format_iso(first_ts),
        "last_comparison_timestamp": last_ts,
        "last_comparison_iso": _format_iso(last_ts),
        "first_cli_comparison_timestamp": first_cli_ts,
        "first_cli_comparison_iso": _format_iso(first_cli_ts),
        "last_cli_comparison_timestamp": last_cli_ts,
        "last_cli_comparison_iso": _format_iso(last_cli_ts),
        "cli_span_seconds": cli_span_seconds,
        "required_total_cli_comparisons": REQUIRED_TOTAL_CLI_COMPARISONS,
        "required_cli_quotas": REQUIRED_CLI_OP_QUOTAS,
        "required_distinct_inputs": REQUIRED_DISTINCT_INPUTS,
        "required_window_seconds": REQUIRED_WINDOW_SECONDS,
        "volume_quotas_met": volume_met,
        "distinct_inputs_met": distinct_inputs_met,
        "quotas_met": quotas_met,
        "span_met": span_met,
        "window_started": window_started,
        "window_active": window_active,
        "window_complete": window_complete,
        "binary_hashes": sorted(list(binary_hashes)),
        "binary_rebuild_detected": binary_rebuild_detected,
        "operations": ops,
        "cli_operations": cli_ops,
        "sources": sources,
    }


def archive_shadow_log() -> Path | None:
    """
    Archives the persistent shadow comparison/discrepancy log file by renaming it
    to a timestamped backup, zeroing in-memory counters, and removing durable markers.
    """
    global _SHADOW_COMPARISONS_COUNT, _LOG_WRITE_FAILURES_COUNT
    _SHADOW_COMPARISONS_COUNT = 0
    _LOG_WRITE_FAILURES_COUNT = 0
    _SHADOW_DISCREPANCIES.clear()
    _invalidate_discrepancy_log_path_cache()

    # Remove all durable write failure markers (Finding AL)
    for marker_path in _get_write_failure_marker_paths():
        try:
            if marker_path.exists():
                marker_path.unlink()
        except OSError:
            pass

    # Remove evaluation manifest next to log file if present (Finding AX)
    try:
        log_file_p = _get_discrepancy_log_path()
        manifest_file = log_file_p.parent / "evaluation_manifest.json"
        if manifest_file.exists():
            manifest_file.unlink()
    except OSError:
        pass

    try:
        log_file = _get_discrepancy_log_path()
        if log_file.exists() and log_file.stat().st_size > 0:
            ts_str = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
            archive_name = f"shadow_discrepancies_archived_{ts_str}.jsonl"
            archive_path = log_file.parent / archive_name
            counter = 1
            while archive_path.exists():
                archive_name = f"shadow_discrepancies_archived_{ts_str}_{counter}.jsonl"
                archive_path = log_file.parent / archive_name
                counter += 1
            try:
                log_file.rename(archive_path)
                return archive_path
            except OSError:
                import shutil

                shutil.copy2(log_file, archive_path)
                with open(log_file, "w", encoding="utf-8") as f:
                    f.truncate(0)
                return archive_path
        elif log_file.exists():
            with open(log_file, "w", encoding="utf-8") as f:
                f.truncate(0)
    except Exception as e:
        logger.warning("Failed to archive shadow log: %s", e)
    return None


def clear_shadow_log() -> Path | None:
    """Archives the persistent shadow log file and resets in-memory counters."""
    return archive_shadow_log()


def reset_shadow_discrepancies() -> None:
    """Resets both in-memory and persistent shadow discrepancies log safely via archiving."""
    reset_discrepancy_warning()
    archive_shadow_log()
