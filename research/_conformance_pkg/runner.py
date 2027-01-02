"""Internal runner submodule for research/conformance.py."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

from research._conformance_pkg.fuzz import generate_fuzz_dataset
from research._conformance_pkg.vectors_core import (
    HERE,
    OUT_DIR,
    tier_policy_vectors,
    url_policy_vectors,
)
from research._conformance_pkg.vectors_verify import write_vectors


def run_differential_test(num_cases: int, seed: int) -> int:
    dataset = generate_fuzz_dataset(num_cases, seed)
    fuzz_file = os.path.join(OUT_DIR, "fuzz_vectors.json")
    with open(fuzz_file, "w", encoding="utf-8") as f:
        json.dump(dataset, f, allow_nan=False)

    core_dir = os.path.join(os.path.dirname(HERE), "core")
    ingest_total = sum(len(v) for v in dataset["ingest_cases"].values())
    verify_loop_total = sum(len(v) for v in dataset["verify_loop_cases"].values())
    print(
        f"Generated {len(dataset['tier_cases'])} tier, {len(dataset['url_cases'])} URL, "
        f"{ingest_total} ingest, and {verify_loop_total} verify_loop fuzz inputs (seed={seed})."
    )
    print("Running differential verification in pai-core...")

    env = os.environ.copy()
    winlibs = r"C:\Users\hp\AppData\Local\Microsoft\WinGet\Packages\BrechtSanders.WinLibs.POSIX.UCRT_Microsoft.Winget.Source_8wekyb3d8bbwe\mingw64\bin"
    cargo_bin = os.path.expanduser(r"~/.cargo/bin")
    env["PATH"] = f"{winlibs};{cargo_bin};" + env.get("PATH", "")
    import shutil

    cargo_exe = shutil.which("cargo", path=env["PATH"]) or os.path.join(
        cargo_bin, "cargo.exe"
    )
    cmd = [cargo_exe, "run", "--quiet", "--", "--differential", fuzz_file]

    proc = subprocess.run(
        cmd, cwd=core_dir, env=env, capture_output=True, text=True, check=False
    )
    print(proc.stdout)
    if proc.stderr:
        print(proc.stderr, file=sys.stderr)

    if os.path.exists(fuzz_file):
        os.remove(fuzz_file)

    if proc.returncode != 0:
        print("Differential fuzz test FAILED with mismatches!")
        return 1
    print("Differential fuzz test PASSED: 0 mismatches!")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description="PAI Conformance Generator & Differential Fuzzer"
    )
    parser.add_argument(
        "--fuzz", type=int, default=0, help="Run differential fuzzer with N inputs"
    )
    parser.add_argument("--seed", type=int, default=42, help="Seed for random fuzzer")
    args = parser.parse_args()

    if args.fuzz > 0:
        sys.exit(run_differential_test(args.fuzz, args.seed))

    write_vectors()
    print(
        f"wrote {len(tier_policy_vectors())} tier vectors, {len(url_policy_vectors())} URL vectors, "
        f"ingest_vectors.json, verify_loop_vectors.json, and ed25519_vectors.json to {OUT_DIR}"
    )
    sys.exit(0)
