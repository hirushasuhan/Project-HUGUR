"""Internal cli submodule for research.pai_setup."""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict
from pathlib import Path

from research._pai_setup_pkg.catalog import (
    load_and_verify_catalog,
    plan_model_selection,
)
from research._pai_setup_pkg.hardware import (
    DEFAULT_CATALOG_PATH,
    CatalogSecurityError,
    collect_hardware_survey,
)
from research._pai_setup_pkg.pull import (
    ProgressEmitter,
    format_bytes_human,
    probe_ollama_daemon,
    pull_model_stream,
)
from research.authenticode_verifier import (  # noqa: E402
    OLLAMA_EXPECTED_SUBJECT as OLLAMA_EXPECTED_SUBJECT,
)
from research.authenticode_verifier import (  # noqa: E402
    OLLAMA_EXPECTED_THUMBPRINT as OLLAMA_EXPECTED_THUMBPRINT,
)
from research.authenticode_verifier import (  # noqa: E402
    OllamaVerificationError as OllamaVerificationError,
)
from research.authenticode_verifier import (  # noqa: E402
    SetupError as SetupError,
)
from research.authenticode_verifier import (  # noqa: E402
    verify_authenticode_publisher as verify_authenticode_publisher,
)

# -----------------------------------------------------------------------------
# CLI and Progress Stream Engine (Appendix C, Findings CG & P4)
# -----------------------------------------------------------------------------


def build_setup_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="PAI Setup Wizard and Hardware Survey Engine (Milestone P6)."
    )
    parser.add_argument(
        "--survey-only",
        action="store_true",
        help="Run local hardware survey and output JSON",
    )
    parser.add_argument("--catalog", default=None, help="Path to signed catalog.json")
    parser.add_argument(
        "--min-catalog-version",
        type=int,
        default=1,
        help="Minimum acceptable catalog version",
    )
    parser.add_argument(
        "--progress-json",
        action="store_true",
        help="Emit Appendix C NDJSON progress events",
    )
    parser.add_argument(
        "--probe-ollama",
        action="store_true",
        help="Check if Ollama daemon is reachable",
    )
    parser.add_argument(
        "--model-drive",
        default=None,
        help="Custom target directory for disk space survey",
    )
    parser.add_argument(
        "--pull-model",
        default=None,
        help="Download a specific model ID via Ollama pull API",
    )
    parser.add_argument(
        "--pull-preselected",
        action="store_true",
        help="Download preselected models from catalog",
    )
    parser.add_argument(
        "--allow-unverified-model",
        action="store_true",
        help="Explicit confirmation to pull models not present in signed catalog",
    )
    return parser


def run_setup(args: argparse.Namespace) -> int:
    """Runs hardware survey, catalog evaluation, and model setup (Milestone P6)."""
    emitter = ProgressEmitter(enabled=getattr(args, "progress_json", False))

    # 1. Hardware Survey
    try:
        survey = collect_hardware_survey(args.model_drive)
        emitter.emit("survey", hardware=asdict(survey))
    except Exception as e:
        emitter.emit("error", code="SURVEY_FAILED", message=str(e))
        print(f"ERROR: Hardware survey failed: {e}", file=sys.stderr)
        return 1

    if args.survey_only:
        print(json.dumps(asdict(survey), indent=2))
        return 0

    # 2. Ollama probe
    ollama_status = probe_ollama_daemon()
    emitter.emit("ollama_status", **ollama_status)

    # 3. Catalog loading and verification
    verified_cat = None
    target_catalog_path: Path | None = None
    if getattr(args, "catalog", None):
        target_catalog_path = Path(args.catalog).resolve()
        if not target_catalog_path.is_file():
            emitter.emit(
                "error",
                code="CATALOG_NOT_FOUND",
                message=f"Catalog not found at {target_catalog_path}",
            )
            print(f"ERROR: Catalog not found at {target_catalog_path}", file=sys.stderr)
            return 1
    elif DEFAULT_CATALOG_PATH.is_file():
        target_catalog_path = DEFAULT_CATALOG_PATH.resolve()

    if target_catalog_path is not None:
        try:
            verified_cat, _ = load_and_verify_catalog(
                catalog_path=target_catalog_path,
                min_version=args.min_catalog_version,
            )
        except CatalogSecurityError as e:
            emitter.emit("error", code="CATALOG_SECURITY_ERROR", message=str(e))
            print(f"ERROR: Catalog verification failed: {e}", file=sys.stderr)
            return 1
        except Exception as e:
            emitter.emit("error", code="CATALOG_LOAD_ERROR", message=str(e))
            print(f"ERROR: Failed to load catalog: {e}", file=sys.stderr)
            return 1
    elif getattr(args, "pull_preselected", False):
        emitter.emit(
            "error",
            code="CATALOG_REQUIRED",
            message="--pull-preselected requires a catalog file. None found at default path or via --catalog.",
        )
        print(
            f"ERROR: Catalog required for --pull-preselected. No catalog found at {DEFAULT_CATALOG_PATH} and --catalog was not specified.",
            file=sys.stderr,
        )
        return 1

    recommendations = []
    if verified_cat:
        # 4. Plan model recommendations
        recommendations = plan_model_selection(verified_cat, survey)
        recs_dicts = [asdict(r) for r in recommendations]
        emitter.emit("fit", recommendations=recs_dicts)

        print(
            "\n================ HUGUR Setup Hardware Survey & Recommendations ================"
        )
        if survey.avail_ram_mb is not None and survey.total_ram_mb is not None:
            print(
                f"RAM:   {survey.avail_ram_mb:.1f} MB available / {survey.total_ram_mb:.1f} MB total ({survey.ram_source})"
            )
        else:
            print(
                f"RAM:   Unknown / Unavailable ({survey.ram_source}); model preselection disabled"
            )
        print(
            f"Disk:  {round(survey.free_disk_bytes / (1024**3), 2)} GB free on {survey.model_drive}"
        )
        print(
            f"GPU:   {survey.gpu_name or 'None'} ({survey.dedicated_vram_mb:.1f} MB VRAM)"
        )
        if survey.npu_detected:
            print(f"NPU:   {survey.npu_name} ({survey.npu_note})")
        print(
            f"Ollama: {'Running (' + ollama_status['version'] + ')' if ollama_status['running'] else 'Not detected'}"
        )

        print("\nModel Catalog Candidates:")
        for r in recommendations:
            flag = "[PRESELECTED]" if r.is_preselected else "[AVAILABLE]"
            print(
                f"  {flag} {r.model_id} ({r.family}) - GPU: {r.fits_gpu.upper()}, Disk: {'OK' if r.fits_disk else 'FAIL'}"
            )
            for rej in r.rejection_reasons:
                print(f"      * {rej}")

    # 5. Milestone P4: Model download execution if requested
    if args.pull_model:
        # Finding CN: Model ID pattern validation
        id_pattern = re.compile(r"^[a-z0-9_.-]+:[a-z0-9_.-]+$")
        if not id_pattern.match(args.pull_model):
            emitter.emit(
                "error",
                code="INVALID_MODEL_ID",
                message=f"Model ID '{args.pull_model}' does not match pattern '<family>:<tag>' (e.g. 'llama3.2:1b')",
            )
            print(
                f"ERROR: Model ID '{args.pull_model}' is invalid. Must match pattern '<family>:<tag>'.",
                file=sys.stderr,
            )
            return 1

        # Finding CN & CW: Check catalog membership, license terms, and unverified confirmation first
        catalog_entry = None
        if verified_cat:
            catalog_entry = next(
                (
                    m
                    for m in verified_cat.get("models", [])
                    if m.get("id") == args.pull_model
                ),
                None,
            )

        expected_digest = None
        expected_bytes = None
        if catalog_entry:
            expected_digest = catalog_entry.get("registry_manifest_digest")
            expected_bytes = catalog_entry.get("download_bytes")
            lic = catalog_entry.get("license", {})
            print(f"\n[CATALOG MODEL] {args.pull_model}")
            print(
                f"  License: {lic.get('name', 'Unknown')} ({lic.get('url', 'N/A')}) - Status: {lic.get('license_status', 'unverified')}"
            )
            print(f"  Signed Catalog Digest: {expected_digest}")
        else:
            print(
                f"\n[WARNING] Model '{args.pull_model}' is NOT present in the signed HUGUR catalog."
            )
            print(
                "  It has not been verified or tested for compatibility or licensing by HUGUR."
            )
            if not args.allow_unverified_model:
                emitter.emit(
                    "error",
                    code="UNVERIFIED_MODEL_REJECTED",
                    message=f"Model '{args.pull_model}' is not in catalog. Pass --allow-unverified-model to confirm.",
                )
                print(
                    "ERROR: Refusing to pull unverified model without explicit confirmation. Pass --allow-unverified-model.",
                    file=sys.stderr,
                )
                return 1

        if not ollama_status["running"]:
            emitter.emit(
                "error",
                code="OLLAMA_NOT_RUNNING",
                message="Ollama daemon is not reachable on localhost",
            )
            print(
                "ERROR: Ollama daemon is not running. Please start Ollama before pulling models.",
                file=sys.stderr,
            )
            return 1

        try:
            print(f"\nStarting model pull for {args.pull_model}...")
            pull_model_stream(
                args.pull_model,
                total_bytes=expected_bytes,
                expected_manifest_digest=expected_digest,
                allow_unverified=args.allow_unverified_model,
                emitter=emitter,
                show_console_bar=True,
            )
        except Exception as e:
            print(f"ERROR: Pull failed: {e}", file=sys.stderr)
            return 1

    elif args.pull_preselected:
        if not ollama_status["running"]:
            emitter.emit(
                "error",
                code="OLLAMA_NOT_RUNNING",
                message="Ollama daemon is not reachable on localhost",
            )
            print(
                "ERROR: Ollama daemon is not running. Please start Ollama before pulling models.",
                file=sys.stderr,
            )
            return 1
        preselected = [r for r in recommendations if r.is_preselected]
        if not preselected:
            print("\nNo models met preselection criteria on this hardware profile.")
            return 0
        for r in preselected:
            # Finding CN: Query expected manifest digest from catalog entry
            cat_entry = next(
                (
                    m
                    for m in (verified_cat or {}).get("models", [])
                    if m.get("id") == r.model_id
                ),
                None,
            )
            expected_digest = (
                cat_entry.get("registry_manifest_digest") if cat_entry else None
            )
            lic = cat_entry.get("license", {}) if cat_entry else {}
            print(
                f"\nPulling preselected model: {r.model_id} ({format_bytes_human(r.download_bytes)})..."
            )
            print(
                f"  License: {lic.get('name', 'Unknown')} ({lic.get('url', 'N/A')}) - Status: {lic.get('license_status', 'unverified')}"
            )
            try:
                pull_model_stream(
                    r.model_id,
                    total_bytes=r.download_bytes,
                    expected_manifest_digest=expected_digest,
                    allow_unverified=args.allow_unverified_model,
                    emitter=emitter,
                    show_console_bar=True,
                )
            except Exception as e:
                print(f"ERROR: Pulling {r.model_id} failed: {e}", file=sys.stderr)
                return 1

    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_setup_parser()
    args = parser.parse_args(argv)
    return run_setup(args)
