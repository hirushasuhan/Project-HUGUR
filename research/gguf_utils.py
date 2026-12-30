"""Leaf GGUF filename, directory walk, and multi-shard bundle utilities.

Extracted from ``research/local_sidecars.py`` to break the circular dependency
between ``research/local_sidecars.py`` and ``research/model_hub.py``.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from research import ingest

_GGUF_QUANT_RE = re.compile(
    r"(?<![A-Za-z0-9])("
    r"IQ[1-4]_(?:XXS|XS|S|M|NL)|"
    r"Q[2-8]_(?:K_(?:XL|XS|L|M|S)|[01]|K)|"
    r"TQ[12]_0|PTQ1_0|MXFP4|FP16|BF16|F16|F32"
    r")(?![A-Za-z0-9])",
    re.IGNORECASE,
)


def parse_gguf_quantization(filename: str) -> str:
    """Extracts canonical GGUF quantization label (e.g. Q4_K_M, Q8_0, IQ4_XS) from a filename."""
    stem = Path(str(filename or "")).stem
    m = _GGUF_QUANT_RE.search(stem)
    if m:
        return m.group(1).upper()
    return "GGUF"


def _walk_safe_gguf_files(
    root_dir: Path,
    *,
    max_depth: int = 0,
    max_files: int | None = None,
    check_ads_and_reserved: bool = True,
    check_root_containment: bool = True,
    rejected_symlinks: list[Path] | None = None,
    is_symlink_fn: Callable[[str], bool] | None = None,
) -> tuple[list[Path], int, bool]:
    """Bounded, symlink-safe recursive directory walker returning (.gguf paths, skipped_symlinks, capped).

    ``max_depth`` is 0-based: ``0`` scans only ``root_dir``, ``1`` scans ``root_dir`` plus
    one level of subdirectories, etc.
    """
    found: list[Path] = []
    skipped_symlinks = 0
    capped = False
    sym_check = is_symlink_fn or ingest._is_symlink_or_reparse
    if not root_dir.is_dir() or root_dir.is_symlink() or sym_check(str(root_dir)):
        return found, skipped_symlinks, capped

    try:
        root_res = root_dir.resolve()
    except OSError:
        return found, skipped_symlinks, capped

    def _walk(cur: Path, depth: int) -> None:
        nonlocal skipped_symlinks, capped
        if depth > max_depth or (max_files is not None and len(found) >= max_files):
            if max_files is not None and len(found) >= max_files:
                capped = True
            return
        try:
            with os.scandir(cur) as it:
                entries = sorted(it, key=lambda e: e.name.lower())
        except OSError:
            return

        for entry in entries:
            if max_files is not None and len(found) >= max_files:
                capped = True
                return
            epath = Path(entry.path)
            if epath.is_symlink() or sym_check(str(epath)):
                skipped_symlinks += 1
                if rejected_symlinks is not None:
                    rejected_symlinks.append(epath)
                continue
            if check_ads_and_reserved and (
                ingest.has_ads_colon(str(epath))
                or ingest.is_reserved_device_name(entry.name)
            ):
                continue
            if check_root_containment:
                try:
                    resolved = epath.resolve()
                    if not resolved.is_relative_to(root_res):
                        skipped_symlinks += 1
                        if rejected_symlinks is not None:
                            rejected_symlinks.append(epath)
                        continue
                except OSError:
                    continue

            if entry.is_dir(follow_symlinks=False):
                if depth < max_depth:
                    _walk(epath, depth + 1)
            elif entry.is_file(follow_symlinks=False) and entry.name.lower().endswith(
                ".gguf"
            ):
                found.append(epath)

    _walk(root_dir, 0)
    return found, skipped_symlinks, capped


def _iter_safe_gguf_files(
    root_dir: Path,
    max_depth: int = 1,
    *,
    max_files: int | None = None,
    rejected_symlinks: list[Path] | None = None,
) -> list[Path]:
    """Iterates non-symlink .gguf files under root_dir up to 1-based max_depth without traversing symlinks."""
    found, _skipped, _capped = _walk_safe_gguf_files(
        root_dir,
        max_depth=max(0, int(max_depth) - 1),
        max_files=max_files,
        rejected_symlinks=rejected_symlinks,
    )
    return found


GGUF_SHARD_RE = re.compile(
    r"^(?P<base>.+?)-(?P<part>\d{5})-of-(?P<total>\d{5})\.gguf$",
    re.IGNORECASE,
)

_GGUF_SHARD_STEM_RE = re.compile(
    r"^(?P<base>.+?)-\d{5}-of-\d{5}$",
    re.IGNORECASE,
)


@dataclass
class GGUFBundle:
    """Grouped local GGUF model bundle (single file or multi-shard split) with optional mmproj."""

    base_name: str
    primary_path: Path
    shard_paths: list[Path]
    shard_count: int
    total_bytes: int
    mmproj_path: str = ""
    is_complete: bool = True
    missing_parts: tuple[int, ...] = ()


def _normalize_gguf_base_name(name: str) -> str:
    """Normalizes a GGUF model name or filename stem by stripping any split-shard suffix."""
    cleaned = str(name or "").strip()
    if cleaned.lower().endswith(".gguf"):
        m_file = GGUF_SHARD_RE.match(cleaned)
        if m_file:
            return m_file.group("base").strip().lower()
        cleaned = cleaned[:-5]
    m_stem = _GGUF_SHARD_STEM_RE.match(cleaned)
    if m_stem:
        return m_stem.group("base").strip().lower()
    return cleaned.lower()


def _select_companion_mmproj(base_name: str, mmproj_candidates: Sequence[Path]) -> str:
    """Selects the best companion mmproj file in the same directory for a model bundle."""
    if not mmproj_candidates:
        return ""
    if len(mmproj_candidates) == 1:
        return str(mmproj_candidates[0])
    base_low = base_name.lower()
    for cand in mmproj_candidates:
        if base_low and base_low in cand.name.lower():
            return str(cand)
    return str(mmproj_candidates[0])


def group_gguf_bundles(
    gguf_files: Sequence[Path],
    *,
    include_incomplete: bool = False,
    is_symlink_fn: Callable[[str], bool] | None = None,
) -> list[GGUFBundle]:
    """Groups GGUF files by parent directory and shard base name, pairing companion mmproj files.

    Excludes ``mmproj`` files from standalone model entries, rejects symlinks/reparse points
    on every shard and ``mmproj`` file, sums byte totals across all shards, and skips
    incomplete split bundles unless ``include_incomplete=True``.
    """
    sym_check = is_symlink_fn or ingest._is_symlink_or_reparse
    by_dir: dict[Path, list[Path]] = {}
    for gf in gguf_files:
        p = Path(gf)
        if p.is_symlink() or sym_check(str(p)):
            continue
        by_dir.setdefault(p.parent, []).append(p)

    bundles: list[GGUFBundle] = []
    for _parent_dir, raw_files in by_dir.items():
        dir_files = sorted(raw_files, key=lambda f: f.name.lower())
        mmproj_candidates = [f for f in dir_files if "mmproj" in f.name.lower()]

        shard_map: dict[str, list[tuple[int, int, str, Path]]] = {}
        standalone_files: list[Path] = []

        for gf in dir_files:
            if "mmproj" in gf.name.lower():
                continue
            m_shard = GGUF_SHARD_RE.match(gf.name)
            if m_shard:
                base_raw = m_shard.group("base")
                bkey = base_raw.lower()
                shard_map.setdefault(bkey, []).append(
                    (
                        int(m_shard.group("part")),
                        int(m_shard.group("total")),
                        base_raw,
                        gf,
                    )
                )
            else:
                standalone_files.append(gf)

        for gf in standalone_files:
            try:
                st_size = gf.stat().st_size
            except OSError:
                continue
            base_name = gf.stem
            bundles.append(
                GGUFBundle(
                    base_name=base_name,
                    primary_path=gf,
                    shard_paths=[gf],
                    shard_count=1,
                    total_bytes=st_size,
                    mmproj_path=_select_companion_mmproj(base_name, mmproj_candidates),
                    is_complete=True,
                    missing_parts=(),
                )
            )

        for _bkey, sparts in shard_map.items():
            sparts.sort(key=lambda t: (t[0], t[3].name.lower()))
            expected_total = max(1, max(t[1] for t in sparts))
            present_parts: set[int] = set()
            valid_shards: list[tuple[int, str, Path, int]] = []
            for part_idx, _total_idx, base_raw, sp in sparts:
                if part_idx < 1 or part_idx > expected_total:
                    continue
                try:
                    st_size = sp.stat().st_size
                except OSError:
                    continue
                if part_idx not in present_parts:
                    present_parts.add(part_idx)
                    valid_shards.append((part_idx, base_raw, sp, st_size))

            if not valid_shards:
                continue

            missing = tuple(
                idx for idx in range(1, expected_total + 1) if idx not in present_parts
            )
            is_complete = len(missing) == 0 and len(valid_shards) == expected_total
            if not is_complete and not include_incomplete:
                continue

            primary_path = valid_shards[0][2]
            base_name = valid_shards[0][1]
            shard_paths = [item[2] for item in valid_shards]
            total_bytes = sum(item[3] for item in valid_shards)
            bundles.append(
                GGUFBundle(
                    base_name=base_name,
                    primary_path=primary_path,
                    shard_paths=shard_paths,
                    shard_count=max(len(shard_paths), expected_total),
                    total_bytes=total_bytes,
                    mmproj_path=_select_companion_mmproj(base_name, mmproj_candidates),
                    is_complete=is_complete,
                    missing_parts=missing,
                )
            )

    return bundles
