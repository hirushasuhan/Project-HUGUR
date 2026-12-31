#!/usr/bin/env python3
"""
Shared provenance header helper for evidence and verification runner scripts.

Consolidates UTC timestamp, host platform, Python runtime/version, Git HEAD,
working-tree clean/DIRTY status (excluding docs/evidence), live working-tree
research/ tree SHA, HEAD:core tree SHA, artifact SHA-256 digests, optional
launcher toolchain metadata, and optional Windows CIM hardware/OS queries.
"""

from __future__ import annotations

import datetime
import hashlib
import os
import platform
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def get_working_tree_research_id(repo_root: Path = REPO_ROOT) -> str:
    """Calculates the exact git tree SHA of the working tree research/ directory."""
    with tempfile.TemporaryDirectory(prefix="git_idx_") as tmp_dir:
        env = os.environ.copy()
        env["GIT_INDEX_FILE"] = os.path.join(tmp_dir, "index")
        subprocess.check_call(
            ["git", "add", "-A", "research"],
            cwd=repo_root,
            env=env,
            stderr=subprocess.DEVNULL,
        )
        return (
            subprocess.check_output(
                ["git", "write-tree", "--prefix=research/"],
                cwd=repo_root,
                env=env,
            )
            .decode()
            .strip()
        )


def is_working_tree_dirty(repo_root: Path = REPO_ROOT) -> bool:
    """Returns True if the working tree has changes outside docs/evidence."""
    porcelain = (
        subprocess.check_output(
            ["git", "status", "--porcelain", "--", ":!docs/evidence"],
            cwd=repo_root,
        )
        .decode()
        .strip()
    )
    return bool(porcelain)


def _format_sha256_line(label: str, digest: str) -> str:
    normalized = label.rstrip(":") + ":"
    return f"{normalized:<17} {digest}"


def _append_windows_cim_lines(lines: list[str]) -> None:
    def run_ps(ps_cmd: str) -> str:
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            return proc.stdout.strip()
        except Exception as exc:
            return f"<query error: {exc}>"

    cpu_info = run_ps("(Get-CimInstance Win32_Processor | Select-Object -First 1).Name")
    cpu_cores = run_ps(
        "(Get-CimInstance Win32_Processor | Select-Object -First 1).NumberOfCores"
    )
    cpu_logical = run_ps(
        "(Get-CimInstance Win32_Processor | Select-Object -First 1).NumberOfLogicalProcessors"
    )
    lines.append(f"Processor:       {cpu_info} ({cpu_cores}C / {cpu_logical}T)")

    gpus = run_ps(
        "(Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name) -join ', '"
    )
    lines.append(f"Video Controller: {gpus}")

    cs_man = run_ps("(Get-CimInstance Win32_ComputerSystem).Manufacturer")
    cs_mod = run_ps("(Get-CimInstance Win32_ComputerSystem).Model")
    ram_bytes = run_ps("(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory")
    try:
        ram_gb = round(int(ram_bytes) / (1024**3), 2)
        lines.append(f"System Model:    {cs_man} {cs_mod} ({ram_gb} GB physical RAM)")
    except Exception:
        lines.append(f"System Model:    {cs_man} {cs_mod}")

    os_caption = run_ps("(Get-CimInstance Win32_OperatingSystem).Caption")
    os_ver = run_ps("(Get-CimInstance Win32_OperatingSystem).Version")
    ubr = run_ps(
        "(Get-ItemProperty 'HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion' -ErrorAction SilentlyContinue).UBR"
    )
    lines.append(
        f"Operating System: {os_caption} [Version {os_ver}.{ubr}] {platform.architecture()[0]}"
    )


def build_machine_header(
    banner_title: str,
    *,
    is_dirty: bool | None = None,
    python_exe: str | None = None,
    extra_file_hashes: Sequence[tuple[str, Path]] | None = None,
    include_toolchain: bool = False,
    include_windows_cim: bool = False,
    payload_dir: Path | None = None,
    repo_root: Path = REPO_ROOT,
) -> str:
    """Builds a standardized machine and repository provenance header."""
    use_windows_cim = include_windows_cim and sys.platform == "win32"
    py_runtime = python_exe or sys.executable

    lines = [
        "=" * 80,
        banner_title,
        "=" * 80,
        f"Timestamp (UTC): {datetime.datetime.now(datetime.UTC).isoformat()}",
        f"Platform:        {platform.platform()}",
        f"Python Runtime:  {py_runtime}",
        f"Python Version:  {sys.version.splitlines()[0]}",
    ]
    if not use_windows_cim:
        lines.append(f"Processor:       {platform.processor()}")

    try:
        head = (
            subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_root)
            .decode()
            .strip()
        )
        lines.append(f"Git HEAD:        {head}")

        dirty = is_working_tree_dirty(repo_root) if is_dirty is None else is_dirty
        lines.append(f"Working Tree:    {'DIRTY' if dirty else 'clean'}")

        res_tree = get_working_tree_research_id(repo_root)
        lines.append(f"Research Tree:   {res_tree}")

        core_tree = (
            subprocess.check_output(["git", "rev-parse", "HEAD:core"], cwd=repo_root)
            .decode()
            .strip()
        )
        lines.append(f"Core Tree:       {core_tree}")
    except Exception as exc:
        lines.append(f"Git Info:        Failed ({exc})")

    core_bin = (
        repo_root
        / "core"
        / "target"
        / "release"
        / ("pai-core.exe" if sys.platform == "win32" else "pai-core")
    )
    if core_bin.is_file():
        core_sha = hashlib.sha256(core_bin.read_bytes()).hexdigest()
        lines.append(f"pai-core SHA256: {core_sha}")

    if extra_file_hashes:
        for label, file_path in extra_file_hashes:
            if file_path.is_file():
                digest = hashlib.sha256(file_path.read_bytes()).hexdigest()
                lines.append(_format_sha256_line(label, digest))

    if include_toolchain:
        try:
            from packaging.build_launcher import get_toolchain_info

            tc = get_toolchain_info()
            lines.append(f"GCC Version:     {tc['compiler_version']}")
            lines.append(f"Windres Version: {tc['windres_version']}")
        except Exception:
            pass

    if use_windows_cim:
        _append_windows_cim_lines(lines)

    if payload_dir:
        lines.append(f"Payload Dir:     {Path(payload_dir).resolve()}")

    lines.append("=" * 80)
    return "\n".join(lines)
