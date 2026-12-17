"""
HUGUR AI / Personal Agentic AI (PAI) - Native Rust Launcher Builder.

Builds the pure-Rust `pai-launcher` binary target from `core/Cargo.toml`
(`core/src/bin/pai_launcher.rs`), linking the shared Ed25519 + SHA-256
verification engine (`core/src/ed25519.rs`, `core/src/updater.rs`) with
compile-time embedded `research/trust.json`.
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger("build_launcher")

REPO_ROOT = Path(__file__).resolve().parent.parent
CORE_MANIFEST = REPO_ROOT / "core" / "Cargo.toml"
LAUNCHER_SRC = REPO_ROOT / "core" / "src" / "bin" / "pai_launcher.rs"


class LauncherBuildError(Exception):
    """Raised when the native launcher cannot be compiled or validated."""


class CompilerNotFoundError(LauncherBuildError):
    """Raised when Cargo/Rustc toolchain is not found on the host system."""


def find_cargo_toolchain() -> Tuple[str, str]:
    """Discovers `cargo` and `rustc` executables on PATH."""
    cargo_path = shutil.which("cargo")
    rustc_path = shutil.which("rustc")
    if not cargo_path or not rustc_path:
        raise CompilerNotFoundError(
            "Rust toolchain (cargo / rustc) not found on PATH to compile pai-launcher. "
            "Install Rust via https://rustup.rs/."
        )
    return cargo_path, rustc_path


def get_toolchain_info(compiler: Optional[str] = None) -> Dict[str, str]:
    """
    Discovers Rust toolchain executable and single-line versions for build provenance logs.
    """
    cargo_exec = shutil.which(compiler) if compiler else shutil.which("cargo")
    rustc_exec = shutil.which("rustc")

    comp_ver = "unknown"
    if rustc_exec:
        try:
            p = subprocess.run(
                [rustc_exec, "--version"], capture_output=True, text=True, timeout=5
            )
            lines = (p.stdout or p.stderr).strip().splitlines()
            if lines:
                comp_ver = lines[0].strip()
        except Exception as e:
            comp_ver = f"unavailable ({e})"

    rc_exec = shutil.which("rc") or shutil.which("windres")
    rc_ver = "none"
    if rc_exec:
        try:
            cmd = (
                [rc_exec, "--version"]
                if "windres" in Path(rc_exec).stem.lower()
                else [rc_exec, "/?"]
            )
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            lines = (p.stdout or p.stderr).strip().splitlines()
            if lines:
                rc_ver = lines[0].strip()
        except Exception as e:
            rc_ver = f"unavailable ({e})"

    return {
        "compiler_type": "cargo-rustc",
        "compiler_exec": cargo_exec or "",
        "compiler_version": comp_ver,
        "windres_exec": rc_exec or "",
        "windres_version": rc_ver,
    }


def verify_launcher_pe(binary_path: Path) -> None:
    """Verifies that the compiled binary is a valid Windows PE (on win32) or ELF (on Linux)."""
    if not binary_path.is_file():
        raise LauncherBuildError(
            f"Compiled launcher binary does not exist at {binary_path}"
        )

    size = binary_path.stat().st_size
    if size < 512:
        raise LauncherBuildError(f"Launcher binary too small ({size} bytes)")

    with open(binary_path, "rb") as f:
        magic = f.read(4)

    if sys.platform == "win32" or binary_path.suffix.lower() == ".exe":
        if not magic.startswith(b"MZ"):
            raise LauncherBuildError(
                f"Compiled launcher magic header is '{magic[:2].hex()}', expected 'MZ' (4d5a) for Windows PE."
            )
    else:
        if not (magic.startswith(b"\x7fELF") or magic.startswith(b"MZ")):
            raise LauncherBuildError(
                f"Compiled launcher magic header is '{magic.hex()}', expected ELF or PE header."
            )


def detect_rustc_host_triple(rustc_exec: str) -> Optional[str]:
    """Parses the `host: <triple>` line from `rustc -vV`."""
    try:
        proc = subprocess.run(
            [rustc_exec, "-vV"], capture_output=True, text=True, timeout=10
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                if line.startswith("host:"):
                    triple = line.split(":", 1)[1].strip()
                    if triple:
                        return triple
    except Exception:
        pass
    return None


def build_launcher(
    out_path: Path,
    source_path: Optional[Path] = None,
    compiler: Optional[str] = None,
    icon_path: Optional[Path] = None,
    trust_json_path: Optional[Path] = None,
    target_dir: Optional[Path] = None,
) -> Path:
    """
    Compiles the Rust `pai-launcher` binary target via Cargo and copies it to `out_path`.
    - On Windows MSVC, enables static CRT (`+crt-static`) with an explicit `--target <host_triple>`
      so Cargo applies `+crt-static` only to target crates (never to host proc-macros like serde_derive)
      and the resulting `pai-launcher.exe` requires no external VC++ runtime DLLs.
    - `trust_json_path` is a compile-time-only override (`PAI_EMBED_TRUST_JSON`) for test harnesses.
    """
    _ = source_path  # Kept for API backwards compatibility
    _ = icon_path  # Embedded automatically via core/build.rs on Windows

    if not CORE_MANIFEST.is_file():
        raise LauncherBuildError(f"Core Cargo.toml not found at {CORE_MANIFEST}")

    cargo_exec, rustc_exec = find_cargo_toolchain()
    if compiler and compiler not in ("cargo", "rustc"):
        logger.debug(
            "Ignoring legacy C compiler flag '%s'; using Cargo (%s)",
            compiler,
            cargo_exec,
        )

    target = Path(out_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)

    tc_info = get_toolchain_info()
    logger.info(
        "Building Rust native launcher using %s...", tc_info["compiler_version"]
    )

    env = os.environ.copy()
    env["SOURCE_DATE_EPOCH"] = "1767225600"  # 2026-01-01 00:00:00 UTC

    if trust_json_path is not None:
        resolved_trust = Path(trust_json_path).resolve()
        if not resolved_trust.is_file():
            raise LauncherBuildError(f"Trust root file not found: {resolved_trust}")
        env["PAI_EMBED_TRUST_JSON"] = str(resolved_trust)
    else:
        env.pop("PAI_EMBED_TRUST_JSON", None)

    rustflags_parts: List[str] = []
    existing_rf = env.get("RUSTFLAGS", "").strip()
    if existing_rf:
        rustflags_parts.append(existing_rf)

    explicit_target: Optional[str] = None
    # Static CRT on Windows MSVC avoids vcruntime140.dll dependency (system DLLs only).
    # Passing `--target <host_triple>` ensures Cargo only applies RUSTFLAGS to target artifacts,
    # preventing `+crt-static` from breaking host proc-macro compilation (e.g. serde_derive).
    if sys.platform == "win32":
        host_triple = detect_rustc_host_triple(rustc_exec)
        if host_triple and host_triple.endswith("-msvc"):
            explicit_target = host_triple
            if "+crt-static" not in existing_rf:
                rustflags_parts.append("-C target-feature=+crt-static")

    if rustflags_parts:
        env["RUSTFLAGS"] = " ".join(rustflags_parts)

    cmd = [
        cargo_exec,
        "build",
        "--release",
        "--manifest-path",
        str(CORE_MANIFEST),
        "--bin",
        "pai-launcher",
    ]
    if explicit_target:
        cmd.extend(["--target", explicit_target])
    if target_dir is not None:
        cmd.extend(["--target-dir", str(Path(target_dir).resolve())])

    proc = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if proc.returncode != 0:
        raise LauncherBuildError(
            f"Cargo build for pai-launcher failed with exit code {proc.returncode}:\n{proc.stderr}\n{proc.stdout}"
        )

    effective_target_dir = (
        Path(target_dir).resolve()
        if target_dir is not None
        else (REPO_ROOT / "core" / "target")
    )
    built_name = "pai-launcher.exe" if sys.platform == "win32" else "pai-launcher"
    if explicit_target:
        built_bin = effective_target_dir / explicit_target / "release" / built_name
    else:
        built_bin = effective_target_dir / "release" / built_name
    if not built_bin.is_file():
        raise LauncherBuildError(f"Expected compiled launcher not found at {built_bin}")

    shutil.copy2(str(built_bin), str(target))
    verify_launcher_pe(target)
    logger.info(
        "Native Rust launcher built at %s (%d bytes)", target, target.stat().st_size
    )
    return target


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compile PAI native Rust launcher via Cargo."
    )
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
        help="Optional compiler hint (legacy compatibility; uses Cargo)",
    )
    parser.add_argument(
        "--trust-json",
        default=None,
        help="Optional compile-time trust.json path override (test harnesses only)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    out_p = Path(args.out)
    built = build_launcher(
        out_p,
        compiler=args.compiler,
        trust_json_path=Path(args.trust_json) if args.trust_json else None,
    )
    print(f"Launcher built: {built} ({built.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
