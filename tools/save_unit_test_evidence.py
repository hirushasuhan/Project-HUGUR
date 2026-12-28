#!/usr/bin/env python3
"""
Executes unit test suites and saves evidence logs with automated machine headers (Findings DA, EN).
Outputs:
  - docs/evidence/payload_tests/test_pai_setup.txt
  - docs/evidence/payload_tests/test_sign_catalog.txt
  - docs/evidence/payload_tests/test_service_manager.txt
  - docs/evidence/payload_tests/test_shell.txt
  - docs/evidence/payload_tests/test_build_payload.txt
  - docs/evidence/payload_tests/test_launcher_and_zip.txt
  - docs/evidence/payload_tests/test_installer_p5.txt
  - docs/evidence/payload_tests/test_make_catalog_input.txt
  - docs/evidence/payload_tests/test_check_pins.txt

Finding EN rules:
  - Checks git status --porcelain and records "Working Tree: clean" or "Working Tree: DIRTY".
  - Calculates and records the real working-tree research tree id.
  - Refuses to run if working tree is dirty unless --allow-dirty is explicitly passed.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.provenance_header import (  # noqa: E402
    build_machine_header,
    is_working_tree_dirty,
)
from tools.provenance_header import (  # noqa: E402
    get_working_tree_research_id as _get_working_tree_research_id,
)


def get_working_tree_research_id() -> str:
    """Calculates the exact git tree SHA of the working tree research/ directory."""
    return _get_working_tree_research_id(REPO_ROOT)


def get_machine_header(suite_title: str, is_dirty: bool | None = None) -> str:
    return build_machine_header(
        f"{suite_title.upper()} - VERIFIED MACHINE & REPOSITORY HEADER (Findings DA, EN)",
        is_dirty=is_dirty,
        extra_file_hashes=(
            ("pai_setup SHA256", REPO_ROOT / "research" / "pai_setup.py"),
            ("pai.iss SHA256", REPO_ROOT / "packaging" / "pai.iss"),
            ("agreement SHA256", REPO_ROOT / "packaging" / "agreement.txt"),
        ),
        include_toolchain=True,
        repo_root=REPO_ROOT,
    )


def run_suite_and_save(
    suite_script: str, output_path: Path, title: str, is_dirty: bool | None = None
) -> None:
    header = get_machine_header(title, is_dirty=is_dirty)
    print(f"Running {suite_script}...")
    res = subprocess.run(
        [sys.executable, suite_script],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    full_log = f"{header}\n\nCommand: python {suite_script}\nExit Code: {res.returncode}\n\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(full_log, encoding="utf-8")
    print(f"[EVIDENCE] Wrote {output_path} (Exit: {res.returncode})")
    if res.returncode != 0:
        raise RuntimeError(
            f"Suite {suite_script} failed with exit code {res.returncode}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Save unit test evidence logs with verified machine headers."
    )
    parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help="Allow running on a dirty working tree (header will record DIRTY)",
    )
    args = parser.parse_args()

    # Finding EN & EQ: Check working tree status at start (excluding docs/evidence/)
    is_dirty = is_working_tree_dirty(REPO_ROOT)

    if is_dirty and not args.allow_dirty:
        print(
            "ERROR: Working tree is dirty. Clean or commit changes before saving evidence, "
            "or pass --allow-dirty.",
            file=sys.stderr,
        )
        sys.exit(1)

    evidence_dir = REPO_ROOT / "docs" / "evidence" / "payload_tests"
    run_suite_and_save(
        "research/tests/test_pai_setup.py",
        evidence_dir / "test_pai_setup.txt",
        "PAI Setup Unit Tests (32 Tests, Milestone P6 & Findings DP, DQ, DR, DY, EF, EH, EM, EP)",
        is_dirty=is_dirty,
    )
    run_suite_and_save(
        "tools/test_sign_catalog.py",
        evidence_dir / "test_sign_catalog.txt",
        "PAI Catalog Sign Tool Tests (9 Tests, ADR-013 & Findings EH, EK, EL, ER)",
        is_dirty=is_dirty,
    )
    run_suite_and_save(
        "research/tests/test_service_manager.py",
        evidence_dir / "test_service_manager.txt",
        "PAI Managed Ollama Service Lifecycle Tests (8 Tests, ADR-014, Findings DS, DT, DU, EA)",
        is_dirty=is_dirty,
    )
    run_suite_and_save(
        "research/tests/test_shell.py",
        evidence_dir / "test_shell.txt",
        "PAI Interactive Terminal Shell REPL Tests (35 Tests, ADR-014, Findings ES, ET, EX, FK, FL, FM, FN, FO, FP)",
        is_dirty=is_dirty,
    )
    run_suite_and_save(
        "tools/test_build_payload.py",
        evidence_dir / "test_build_payload.txt",
        "PAI Build Payload Unit Tests (19 Tests, Milestone P2/P3, Finding EO)",
        is_dirty=is_dirty,
    )
    run_suite_and_save(
        "tools/test_launcher_and_zip.py",
        evidence_dir / "test_launcher_and_zip.txt",
        "PAI Launcher and Portable Zip Tests (21 Tests, Milestone P2)",
        is_dirty=is_dirty,
    )
    run_suite_and_save(
        "tools/test_installer_p5.py",
        evidence_dir / "test_installer_p5.txt",
        "PAI Inno Setup Installer Tests (20 Tests, Icon & Findings DK, DL, DM, DN, Milestone P5)",
        is_dirty=is_dirty,
    )
    run_suite_and_save(
        "tools/test_make_catalog_input.py",
        evidence_dir / "test_make_catalog_input.txt",
        "PAI Catalog Input Generator Tests (16 Tests, ADR-013, Milestone C1, Findings FQ, FR, FS, FT, FU, FW, FX)",
        is_dirty=is_dirty,
    )
    run_suite_and_save(
        "tools/test_check_pins.py",
        evidence_dir / "test_check_pins.txt",
        "PAI Pin Consistency Check Tests (7 Tests, Milestone D1/D2, Findings GB, GD, GE)",
        is_dirty=is_dirty,
    )


if __name__ == "__main__":
    main()
