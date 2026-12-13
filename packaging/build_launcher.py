"""
Personal Agentic AI (PAI) - Native Launcher Builder.

Part of Milestone P2 for the v1.1.0 Packaging and Installer subsystem.
Specification: docs/PACKAGING_SPEC.md, docs/adr/ADR-013-installer-and-distribution.md
Agent brief: docs/AGENT_BRIEF_PACKAGING.md

Builds `packaging/launcher/launcher.c` into a high-performance, zero-dependency,
fail-closed native PE executable (`pai.exe`).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

logger = logging.getLogger("build_launcher")

LAUNCHER_DIR = Path(__file__).resolve().parent / "launcher"
LAUNCHER_SRC = LAUNCHER_DIR / "launcher.c"
LAUNCHER_EXTRA_SRCS = [
    LAUNCHER_DIR / "ed25519_verify.c",
    LAUNCHER_DIR / "manifest_parser.c",
]
DEFAULT_TRUST_JSON = Path(__file__).resolve().parent.parent / "research" / "trust.json"

_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_KEY_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class LauncherBuildError(Exception):
    """Raised when the native launcher cannot be compiled or validated."""


HARDENING_FLAGS_GCC = [
    "-std=gnu99",
    "-O2",
    "-s",
    "-Wall",
    "-Wextra",
    "-Werror",
    "-municode",
    "-Wl,--dynamicbase",
    "-Wl,--nxcompat",
    "-Wl,--high-entropy-va",
    "-Wl,--no-insert-timestamp",
]
LINK_LIBS_GCC = [
    "-lbcrypt",
]
HARDENING_FLAGS_MSVC = [
    "/O2",
    "/W4",
    "/WX",
    "/D_CRT_SECURE_NO_WARNINGS",
    "/DUNICODE",
    "/D_UNICODE",
]
LINK_FLAGS_MSVC = [
    "/link",
    "/BREPRO",
    "/DYNAMICBASE",
    "/NXCOMPAT",
    "/HIGHENTROPYVA",
    "bcrypt.lib",
]


def generate_trust_keys_header(trust_json_path: Path, out_header_path: Path) -> Path:
    """
    Generates a deterministic C header (`trust_keys.h`) from `research/trust.json`
    so the native launcher embeds the Ed25519 trust root at compile time.
    """
    tp = Path(trust_json_path).resolve()
    if not tp.is_file():
        raise LauncherBuildError(f"Trust root JSON not found at {tp}")

    try:
        data = json.loads(tp.read_text(encoding="utf-8"))
    except Exception as e:
        raise LauncherBuildError(f"Failed to parse trust root JSON at {tp}: {e}") from e

    keys = data.get("keys")
    if not isinstance(keys, list) or not keys:
        raise LauncherBuildError(f"Trust root JSON at {tp} must contain a non-empty 'keys' array")

    const_sha = data.get("constitution_sha256", "")
    if not isinstance(const_sha, str) or not _HEX64_RE.match(const_sha):
        raise LauncherBuildError(f"Trust root JSON at {tp} has invalid 'constitution_sha256'")

    entries: List[str] = []
    for idx, k in enumerate(keys):
        if not isinstance(k, dict):
            raise LauncherBuildError(f"Trust key #{idx} is not an object")
        kid = k.get("id", "")
        pub_hex = k.get("public_hex", "")
        revoked = k.get("revoked", False)
        if not isinstance(kid, str) or not _KEY_ID_RE.match(kid):
            raise LauncherBuildError(f"Trust key #{idx} has invalid id: {kid!r}")
        if not isinstance(pub_hex, str) or not _HEX64_RE.match(pub_hex):
            raise LauncherBuildError(f"Trust key '{kid}' has invalid 64-hex public_hex")
        if not isinstance(revoked, bool):
            raise LauncherBuildError(f"Trust key '{kid}' has non-boolean 'revoked' field")

        pub_bytes = bytes.fromhex(pub_hex)
        byte_list = ", ".join(f"0x{b:02x}" for b in pub_bytes)
        entries.append(
            f'    {{ "{kid}", {{ {byte_list} }}, {1 if revoked else 0} }}'
        )

    header_lines = [
        "/* Auto-generated from research/trust.json by packaging/build_launcher.py. Do not edit. */",
        "#ifndef PAI_TRUST_KEYS_H",
        "#define PAI_TRUST_KEYS_H",
        "",
        '#include "manifest_parser.h"',
        "",
        f'#define PAI_CONSTITUTION_SHA256 "{const_sha.lower()}"',
        "",
        "static const pai_trust_key_t PAI_TRUST_KEYS[] = {",
        ",\n".join(entries),
        "};",
        "",
        f"#define PAI_TRUST_KEY_COUNT ((size_t){len(entries)}u)",
        "",
        "#endif /* PAI_TRUST_KEYS_H */",
        "",
    ]

    out_p = Path(out_header_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text("\n".join(header_lines), encoding="utf-8")
    return out_p


class CompilerNotFoundError(LauncherBuildError):
    """Raised when no compatible C compiler is found on the host system."""


def find_c_compiler() -> Tuple[str, str, List[str]]:
    """
    Discovers an available C compiler on Windows/host.
    Returns (compiler_name, executable_path, default_flags).
    """
    # 1. Check gcc (e.g. MinGW-w64 / LLVM-MinGW)
    gcc_path = shutil.which("gcc")
    if gcc_path:
        return "gcc", gcc_path, HARDENING_FLAGS_GCC

    # 2. Check clang
    clang_path = shutil.which("clang")
    if clang_path:
        return "clang", clang_path, HARDENING_FLAGS_GCC

    # 3. Check MSVC cl.exe
    cl_path = shutil.which("cl")
    if cl_path:
        return "cl", cl_path, HARDENING_FLAGS_MSVC

    raise CompilerNotFoundError(
        "No compatible C compiler (gcc, clang, cl) found on PATH to compile launcher. "
        "Please install LLVM-MinGW, MinGW-w64, or Visual Studio Build Tools."
    )


def get_toolchain_info(compiler: Optional[str] = None) -> Dict[str, str]:
    """
    Discovers toolchain compiler and resource compiler executables and single-line versions.
    Used for recording compiler provenance in installer build logs (Finding DO).
    """
    if compiler:
        comp_exec = shutil.which(compiler)
        comp_type = compiler.lower()
    else:
        try:
            comp_type, comp_exec, _ = find_c_compiler()
        except CompilerNotFoundError:
            comp_type, comp_exec = "unknown", None

    comp_ver = "unknown"
    if comp_exec:
        try:
            cmd = [comp_exec, "--version"] if "cl" not in comp_type else [comp_exec]
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            lines = (p.stdout or p.stderr).strip().splitlines()
            if lines:
                comp_ver = lines[0].strip()
        except Exception as e:
            comp_ver = f"unavailable ({e})"

    rc_exec = None
    if comp_type in ("gcc", "clang"):
        rc_exec = shutil.which("windres")
    elif comp_type == "cl":
        rc_exec = shutil.which("rc")

    rc_ver = "none"
    if rc_exec:
        try:
            cmd = [rc_exec, "--version"] if "rc" not in Path(rc_exec).stem.lower() else [rc_exec, "/?"]
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            lines = (p.stdout or p.stderr).strip().splitlines()
            if lines:
                rc_ver = lines[0].strip()
        except Exception as e:
            rc_ver = f"unavailable ({e})"

    return {
        "compiler_type": comp_type,
        "compiler_exec": comp_exec or "",
        "compiler_version": comp_ver,
        "windres_exec": rc_exec or "",
        "windres_version": rc_ver,
    }


def verify_launcher_pe(binary_path: Path) -> None:
    """Verifies that the compiled binary is a valid Windows PE file."""
    if not binary_path.is_file():
        raise LauncherBuildError(f"Compiled launcher binary does not exist at {binary_path}")

    size = binary_path.stat().st_size
    if size < 512:
        raise LauncherBuildError(f"Launcher binary too small ({size} bytes)")

    with open(binary_path, "rb") as f:
        magic = f.read(2)
        if magic != b"MZ":
            raise LauncherBuildError(
                f"Compiled launcher magic header is '{magic.hex()}', expected 'MZ' (4d5a) for Windows PE."
            )


def _recompute_pe_checksum(data: bytearray, checksum_offset: int) -> int:
    """Computes standard Windows PE CheckSumMappedFile value."""
    struct.pack_into("<I", data, checksum_offset, 0)
    total = 0
    length = len(data)
    for i in range(0, length - (length % 2), 2):
        total += data[i] | (data[i + 1] << 8)
        total = (total & 0xFFFF) + (total >> 16)
    if length % 2:
        total += data[-1]
        total = (total & 0xFFFF) + (total >> 16)
    total = (total & 0xFFFF) + (total >> 16)
    return (total + length) & 0xFFFFFFFF


def _normalize_pe_timestamps(binary_path: Path, timestamp: int = 0) -> None:
    """
    Normalizes PE COFF, Resource Directory (.rsrc), and Debug Directory timestamps
    to a deterministic value (0) so builds across different toolchains/timestamps
    are bit-for-bit reproducible. Recomputes PE CheckSum if non-zero.
    """
    data = bytearray(binary_path.read_bytes())
    if len(data) < 0x40 or data[:2] != b"MZ":
        return

    pe_offset = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_offset + 24 > len(data) or data[pe_offset : pe_offset + 4] != b"PE\x00\x00":
        return

    modified = False
    ts_val = timestamp & 0xFFFFFFFF

    # 1. COFF FileHeader.TimeDateStamp
    if struct.unpack_from("<I", data, pe_offset + 8)[0] != ts_val:
        struct.pack_into("<I", data, pe_offset + 8, ts_val)
        modified = True

    num_sections = struct.unpack_from("<H", data, pe_offset + 6)[0]
    opt_size = struct.unpack_from("<H", data, pe_offset + 20)[0]
    opt_offset = pe_offset + 24
    if opt_size < 68 or opt_offset + opt_size > len(data):
        if modified:
            binary_path.write_bytes(data)
        return

    opt_magic = struct.unpack_from("<H", data, opt_offset)[0]
    if opt_magic == 0x10B:  # PE32
        num_rva_offset = opt_offset + 92
        dd_offset = opt_offset + 96
    elif opt_magic == 0x20B:  # PE32+
        num_rva_offset = opt_offset + 108
        dd_offset = opt_offset + 112
    else:
        if modified:
            binary_path.write_bytes(data)
        return

    checksum_offset = opt_offset + 64
    sec_offset = opt_offset + opt_size
    sections: List[Tuple[int, int, int, int]] = []
    for i in range(num_sections):
        off = sec_offset + i * 40
        if off + 40 > len(data):
            break
        vsize, vaddr, rsize, raddr = struct.unpack_from("<IIII", data, off + 8)
        sections.append((vaddr, vsize, raddr, rsize))

    def rva_to_off(rva: int) -> Optional[int]:
        for va, vs, ra, rs in sections:
            span = max(vs, rs)
            if va <= rva < va + span and (rva - va) < rs:
                return ra + (rva - va)
        return None

    if num_rva_offset + 4 <= opt_offset + opt_size:
        num_dd = min(struct.unpack_from("<I", data, num_rva_offset)[0], 16)

        # 0. Export Directory TimeDateStamp (DataDirectory[0])
        if num_dd > 0 and dd_offset + 8 <= opt_offset + opt_size:
            exp_rva, exp_size = struct.unpack_from("<II", data, dd_offset)
            exp_off = rva_to_off(exp_rva) if (exp_rva and exp_size >= 8) else None
            if exp_off is not None and exp_off + 8 <= len(data):
                if struct.unpack_from("<I", data, exp_off + 4)[0] != ts_val:
                    struct.pack_into("<I", data, exp_off + 4, ts_val)
                    modified = True

        # 1. Import Directory TimeDateStamp fields (DataDirectory[1])
        if num_dd > 1 and dd_offset + 16 <= opt_offset + opt_size:
            imp_rva, imp_size = struct.unpack_from("<II", data, dd_offset + 8)
            imp_off = rva_to_off(imp_rva) if (imp_rva and imp_size >= 20) else None
            if imp_off is not None:
                pos = imp_off
                while pos + 20 <= len(data) and (pos - imp_off) < imp_size:
                    if data[pos : pos + 20] == b"\x00" * 20:
                        break
                    if struct.unpack_from("<I", data, pos + 4)[0] != ts_val:
                        struct.pack_into("<I", data, pos + 4, ts_val)
                        modified = True
                    pos += 20

        # 2. Resource Directory (.rsrc) TimeDateStamp fields (DataDirectory[2])
        if num_dd > 2 and dd_offset + 24 <= opt_offset + opt_size:
            rsrc_rva, rsrc_size = struct.unpack_from("<II", data, dd_offset + 16)
            rsrc_base = rva_to_off(rsrc_rva) if (rsrc_rva and rsrc_size) else None
            if rsrc_base is not None:
                visited: Set[int] = set()
                stack = [0]
                while stack and len(visited) < 4096:
                    rel = stack.pop()
                    if rel in visited or rsrc_base + rel + 16 > len(data):
                        continue
                    visited.add(rel)
                    node_off = rsrc_base + rel
                    if struct.unpack_from("<I", data, node_off + 4)[0] != ts_val:
                        struct.pack_into("<I", data, node_off + 4, ts_val)
                        modified = True
                    n_named, n_id = struct.unpack_from("<HH", data, node_off + 12)
                    n_entries = n_named + n_id
                    for idx in range(n_entries):
                        entry_off = node_off + 16 + idx * 8
                        if entry_off + 8 > len(data):
                            break
                        offset_to_data = struct.unpack_from("<I", data, entry_off + 4)[0]
                        if offset_to_data & 0x80000000:
                            stack.append(offset_to_data & 0x7FFFFFFF)

        # 3. Debug Directory TimeDateStamp fields (DataDirectory[6])
        if num_dd > 6 and dd_offset + 56 <= opt_offset + opt_size:
            dbg_rva, dbg_size = struct.unpack_from("<II", data, dd_offset + 48)
            dbg_off = rva_to_off(dbg_rva) if (dbg_rva and dbg_size >= 28) else None
            if dbg_off is not None:
                for idx in range(dbg_size // 28):
                    entry_off = dbg_off + idx * 28
                    if entry_off + 28 > len(data):
                        break
                    if struct.unpack_from("<I", data, entry_off + 4)[0] != ts_val:
                        struct.pack_into("<I", data, entry_off + 4, ts_val)
                        modified = True

        # 4. Load Config Directory TimeDateStamp (DataDirectory[10])
        if num_dd > 10 and dd_offset + 88 <= opt_offset + opt_size:
            lc_rva, lc_size = struct.unpack_from("<II", data, dd_offset + 80)
            lc_off = rva_to_off(lc_rva) if (lc_rva and lc_size >= 8) else None
            if lc_off is not None and lc_off + 8 <= len(data):
                if struct.unpack_from("<I", data, lc_off + 4)[0] != ts_val:
                    struct.pack_into("<I", data, lc_off + 4, ts_val)
                    modified = True

        # 5. Bound Import Directory TimeDateStamp (DataDirectory[11])
        if num_dd > 11 and dd_offset + 96 <= opt_offset + opt_size:
            bi_rva, bi_size = struct.unpack_from("<II", data, dd_offset + 88)
            bi_off = rva_to_off(bi_rva) if (bi_rva and bi_size >= 8) else None
            if bi_off is not None:
                pos = bi_off
                while pos + 8 <= len(data) and (pos - bi_off) < bi_size:
                    if data[pos : pos + 8] == b"\x00" * 8:
                        break
                    if struct.unpack_from("<I", data, pos)[0] != ts_val:
                        struct.pack_into("<I", data, pos, ts_val)
                        modified = True
                    pos += 8

        # 6. Delay Import Directory TimeDateStamp (DataDirectory[13])
        if num_dd > 13 and dd_offset + 112 <= opt_offset + opt_size:
            di_rva, di_size = struct.unpack_from("<II", data, dd_offset + 104)
            di_off = rva_to_off(di_rva) if (di_rva and di_size >= 32) else None
            if di_off is not None:
                pos = di_off
                while pos + 32 <= len(data) and (pos - di_off) < di_size:
                    if data[pos : pos + 32] == b"\x00" * 32:
                        break
                    if struct.unpack_from("<I", data, pos + 28)[0] != ts_val:
                        struct.pack_into("<I", data, pos + 28, ts_val)
                        modified = True
                    pos += 32

    if modified:
        if struct.unpack_from("<I", data, checksum_offset)[0] != 0:
            new_csum = _recompute_pe_checksum(data, checksum_offset)
            struct.pack_into("<I", data, checksum_offset, new_csum)
        binary_path.write_bytes(data)


def build_launcher(
    out_path: Path,
    source_path: Optional[Path] = None,
    compiler: Optional[str] = None,
    icon_path: Optional[Path] = None,
    trust_json_path: Optional[Path] = None,
) -> Path:
    """
    Compiles launcher.c (with vendored RFC 8032 Ed25519 verifier and strict JSON parser)
    into a native Windows executable at out_path.
    Generates trust_keys.h from research/trust.json (or trust_json_path) during the build.
    Optionally embeds an icon resource if an icon file and resource compiler are available.
    """
    src = Path(source_path) if source_path else LAUNCHER_SRC
    if not src.is_file():
        raise LauncherBuildError(f"Launcher source file not found at {src}")

    extra_srcs = [p for p in LAUNCHER_EXTRA_SRCS if p.is_file()]
    if len(extra_srcs) != len(LAUNCHER_EXTRA_SRCS):
        missing = [str(p) for p in LAUNCHER_EXTRA_SRCS if not p.is_file()]
        raise LauncherBuildError(f"Required launcher source files missing: {missing}")

    trust_src = Path(trust_json_path) if trust_json_path else DEFAULT_TRUST_JSON

    target = Path(out_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)

    if compiler:
        comp_exec = shutil.which(compiler)
        if not comp_exec:
            raise CompilerNotFoundError(f"Specified compiler '{compiler}' not found on PATH.")
        comp_type = compiler.lower()
        if "cl" in comp_type:
            flags = HARDENING_FLAGS_MSVC
        else:
            flags = HARDENING_FLAGS_GCC
    else:
        comp_type, comp_exec, flags = find_c_compiler()

    tc_info = get_toolchain_info(compiler=comp_exec)
    logger.info("Building native launcher using %s (%s)...", comp_type, comp_exec)
    logger.info(
        "Launcher build toolchain (Finding DO): compiler: %s, windres: %s",
        tc_info["compiler_version"],
        tc_info["windres_version"],
    )

    # Resolve icon
    if icon_path is None:
        default_ico = Path(__file__).resolve().parent / "assets" / "pai.ico"
        if default_ico.is_file():
            icon_path = default_ico

    res_obj_name: Optional[str] = None
    temp_dir_ctx = tempfile.TemporaryDirectory(prefix="pai_launcher_build_")
    tmp_build_dir = Path(temp_dir_ctx.name)

    try:
        # Ensure bit-for-bit reproducible binary timestamps (reproducible build standard)
        env = os.environ.copy()
        env["SOURCE_DATE_EPOCH"] = "1767225600"  # 2026-01-01 00:00:00 UTC

        # Stage headers and sources inside isolated tmp_build_dir so compilation uses purely relative paths
        for hdr in LAUNCHER_DIR.glob("*.h"):
            if hdr.name != "trust_keys.h":
                shutil.copy2(str(hdr), str(tmp_build_dir / hdr.name))

        # Generate trust_keys.h from trust.json into isolated temporary include dir
        generate_trust_keys_header(trust_src, tmp_build_dir / "trust_keys.h")

        if icon_path and Path(icon_path).is_file():
            shutil.copy2(str(Path(icon_path).resolve()), str(tmp_build_dir / "pai.ico"))
            rc_file = tmp_build_dir / "launcher.rc"
            rc_file.write_text('1 ICON "pai.ico"\n', encoding="utf-8")

            if comp_type in ("gcc", "clang"):
                windres = shutil.which("windres")
                if windres:
                    out_res = tmp_build_dir / "launcher_res.o"
                    p_rc = subprocess.run(
                        [windres, "-i", "launcher.rc", "-o", "launcher_res.o"],
                        cwd=str(tmp_build_dir),
                        capture_output=True,
                        text=True,
                        env=env,
                    )
                    if p_rc.returncode == 0 and out_res.is_file():
                        res_obj_name = "launcher_res.o"
            elif comp_type == "cl":
                rc = shutil.which("rc")
                if rc:
                    out_res = tmp_build_dir / "launcher.res"
                    p_rc = subprocess.run(
                        [rc, "/folauncher.res", "launcher.rc"],
                        cwd=str(tmp_build_dir),
                        capture_output=True,
                        text=True,
                        env=env,
                    )
                    if p_rc.returncode == 0 and out_res.is_file():
                        res_obj_name = "launcher.res"

        extra_objs = [res_obj_name] if res_obj_name else []
        all_srcs = [src] + extra_srcs
        rel_srcs: List[str] = []
        for src_p in all_srcs:
            shutil.copy2(str(src_p), str(tmp_build_dir / src_p.name))
            rel_srcs.append(src_p.name)
        staged_out = tmp_build_dir / "pai.exe"

        if comp_type in ("gcc", "clang"):
            compile_flags = [f for f in flags if not f.startswith("-Wl,") and f != "-s"]
            link_flags = [f for f in flags if f.startswith("-Wl,") or f in ("-s", "-municode")]
            inc_flags = ["-I."]
            tmp_resolved = tmp_build_dir.resolve()
            repro_flags = [
                "-frandom-seed=pai-launcher",
                f"-ffile-prefix-map={tmp_build_dir}=/pai_build",
                f"-ffile-prefix-map={tmp_build_dir.as_posix()}=/pai_build",
                f"-ffile-prefix-map={tmp_resolved}=/pai_build",
                f"-ffile-prefix-map={tmp_resolved.as_posix()}=/pai_build",
            ]
            obj_names: List[str] = []
            for idx, src_name in enumerate(rel_srcs):
                obj_name = f"obj_{idx}_{Path(src_name).stem}.o"
                c_cmd = (
                    [comp_exec]
                    + inc_flags
                    + compile_flags
                    + repro_flags
                    + ["-c", src_name, "-o", obj_name]
                )
                c_proc = subprocess.run(c_cmd, cwd=str(tmp_build_dir), capture_output=True, text=True, env=env)
                if c_proc.returncode != 0:
                    raise LauncherBuildError(
                        f"Launcher compilation failed for {src_name} (exit code {c_proc.returncode}):\n"
                        f"{c_proc.stderr}\n{c_proc.stdout}"
                    )
                obj_names.append(obj_name)

            static_flags = ["-static-libgcc"] if comp_type == "gcc" else []
            l_cmd = (
                [comp_exec]
                + link_flags
                + static_flags
                + obj_names
                + extra_objs
                + ["-o", "pai.exe"]
                + LINK_LIBS_GCC
            )
            proc = subprocess.run(l_cmd, cwd=str(tmp_build_dir), capture_output=True, text=True, env=env)
            if proc.returncode != 0:
                raise LauncherBuildError(
                    f"Launcher link failed with exit code {proc.returncode}:\n{proc.stderr}\n{proc.stdout}"
                )
        elif comp_type == "cl":
            inc_flags = ["/I."]
            cmd = (
                [comp_exec]
                + inc_flags
                + flags
                + ["/Fo.\\"]
                + rel_srcs
                + extra_objs
                + ["/Fe:pai.exe"]
                + LINK_FLAGS_MSVC
            )
            proc = subprocess.run(cmd, cwd=str(tmp_build_dir), capture_output=True, text=True, env=env)
            if proc.returncode != 0:
                raise LauncherBuildError(
                    f"Launcher compilation failed with exit code {proc.returncode}:\n{proc.stderr}\n{proc.stdout}"
                )
        else:
            raise LauncherBuildError(f"Unsupported compiler type: {comp_type}")

        _normalize_pe_timestamps(staged_out, timestamp=0)
        shutil.copy2(str(staged_out), str(target))
    finally:
        try:
            temp_dir_ctx.cleanup()
        except Exception:
            pass

    verify_launcher_pe(target)
    logger.info("Native launcher successfully compiled to %s (%d bytes)", target, target.stat().st_size)
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="Compile PAI native Windows launcher.")
    parser.add_argument(
        "--out",
        "-o",
        required=True,
        help="Target output executable path (e.g. dist/bin/pai.exe)",
    )
    parser.add_argument(
        "--compiler",
        "-c",
        default=None,
        help="Force specific compiler executable (gcc, clang, cl)",
    )
    parser.add_argument(
        "--trust-json",
        default=None,
        help="Path to trust.json (defaults to research/trust.json)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    out_p = Path(args.out)
    trust_p = Path(args.trust_json) if args.trust_json else None
    built = build_launcher(out_p, compiler=args.compiler, trust_json_path=trust_p)
    print(f"Launcher built: {built} ({built.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
