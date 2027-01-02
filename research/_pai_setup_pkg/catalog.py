"""Internal catalog submodule for research.pai_setup."""

from __future__ import annotations

import datetime
import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from research._pai_setup_pkg.hardware import (
    DEFAULT_CATALOG_PATH,
    MODULE_DIR,
    CatalogSecurityError,
    HardwareProfile,
    ed25519_ref,
    logger,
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
# Signed Catalog Verification (§5, Appendix B, Findings CB, CD, CD2)
# -----------------------------------------------------------------------------
def canonical_json_bytes(doc: dict[str, Any]) -> bytes:
    """Produces deterministic canonical UTF-8 bytes for cryptographic signing."""
    # Omit signature field during canonical serialization
    d = {k: v for k, v in doc.items() if k != "signature"}
    return json.dumps(
        d, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def load_trust_keys(trust_path: Path | str | None = None) -> list[dict[str, Any]]:
    """
    Loads trusted verification keys strictly from trust.json.
    Hard Rules (Findings CB & CK):
      - In the installed product the ONLY trust root is <install root>\\research\\trust.json
      - An explicit path argument is allowed for tests and developer runs only, and is
        NEVER read from the environment or user profile.
      - User-profile locations (%LOCALAPPDATA%\\PAI, ~/.pai) and PAI_TRUST_PATH are strictly ignored.
      - Fails closed if missing, empty, or has no active keys.
    """
    resolved_path: Path | None = None

    if trust_path:
        p = Path(trust_path)
        if not p.is_file():
            raise CatalogSecurityError(
                f"Specified trust root file does not exist: {p} (fail-closed)"
            )
        resolved_path = p
    else:
        # Findings CK & CP: Locate research\trust.json strictly relative to the running module's location.
        # Environment variables (including PAI_INSTALL_DIR and PAI_TRUST_PATH) and user-profile paths
        # are strictly IGNORED to prevent caller environment manipulation of the trust root.
        module_dir = MODULE_DIR
        for cand in [
            module_dir / "trust.json",
            module_dir / "research" / "trust.json",
            module_dir.parent / "research" / "trust.json",
        ]:
            if cand.is_file():
                resolved_path = cand
                break

    if resolved_path is None:
        raise CatalogSecurityError(
            "Trust root 'trust.json' not found in module directory; cannot verify catalog (fail-closed, Findings CB, CK, CP)"
        )

    try:
        data = json.loads(resolved_path.read_text(encoding="utf-8"))
    except Exception as e:
        raise CatalogSecurityError(
            f"Failed to read trust root '{resolved_path}': {e}"
        ) from e

    keys = data.get("keys")
    if not isinstance(keys, list) or len(keys) == 0:
        raise CatalogSecurityError(
            f"Trust root '{resolved_path}' contains no keys (fail-closed)"
        )

    active_keys = [
        k for k in keys if isinstance(k, dict) and not k.get("revoked", False)
    ]
    if not active_keys:
        raise CatalogSecurityError(
            f"No active unrevoked keys in trust root '{resolved_path}' (fail-closed)"
        )

    return active_keys


def get_catalog_state_path() -> Path:
    """
    Returns path to the per-user catalog state file storing highest seen version.
    Finding CM: If catalog_state.json is corrupted or deleted, the highest seen
    version reads as 0, so monotonic rollback defense resets. This is an expected
    and acceptable property of an unprivileged per-user state file; it prevents
    downgrade replay attacks during normal operation.
    """
    user_dir = Path(os.environ.get("LOCALAPPDATA", os.path.expanduser("~"))) / "PAI"
    return user_dir / "catalog_state.json"


def get_highest_seen_catalog_version(state_path: Path | str | None = None) -> int:
    """Reads highest seen catalog version from persistent state file (Finding CD)."""
    p = Path(state_path) if state_path else get_catalog_state_path()
    if not p.is_file():
        return 0
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return int(data.get("highest_catalog_version", 0))
    except Exception:
        return 0


def record_catalog_version(version: int, state_path: Path | str | None = None) -> None:
    """Persists highest accepted catalog version to prevent replay rollbacks (Finding CD)."""
    p = Path(state_path) if state_path else get_catalog_state_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        current_highest = get_highest_seen_catalog_version(p)
        if version > current_highest:
            state = {
                "highest_catalog_version": version,
                "updated_utc": datetime.datetime.now(datetime.UTC).isoformat(),
            }
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
            shutil.move(str(tmp), str(p))
    except Exception as e:
        logger.warning("Failed to persist catalog version state: %s", e)


def verify_catalog_payload(
    catalog_data: dict[str, Any],
    trust_keys: list[dict[str, Any]] | None = None,
    min_version: int | None = None,
    state_path: Path | str | None = None,
    enforce_freshness: bool = True,
) -> dict[str, Any]:
    """
    Verifies a catalog dictionary against all security policies:
      1. Required fields: kind, catalog_version, issued_utc, models, signature.
      2. Kind check: kind == "catalog" (purpose separation).
      3. Demo check: demo == True rejected in production (Finding CD2).
      4. Monotonic version: catalog_version >= max(min_version, highest_seen).
      5. Freshness check: issued_utc not older than 90 days.
      6. Strict schema: valid model IDs, sizes > 0, manifest digests matching sha256 regex.
      7. Detached Ed25519 signature checked against active unrevoked trust keys.
    """
    # 1. Required top-level fields
    for req in ("kind", "catalog_version", "issued_utc", "models", "signature"):
        if req not in catalog_data:
            raise CatalogSecurityError(f"Catalog missing required field: {req!r}")

    # 2. Kind check
    if catalog_data.get("kind") != "catalog":
        raise CatalogSecurityError(
            f"Invalid catalog kind {catalog_data.get('kind')!r}; must be 'catalog'"
        )

    # 3. Demo check (Finding CD2)
    if catalog_data.get("demo") is True:
        raise CatalogSecurityError(
            "Demo catalogs are rejected in production (Finding CD2)"
        )

    # 4. Monotonic version check & Replay Rollback Defense (Finding CD)
    cat_ver = catalog_data["catalog_version"]
    if not isinstance(cat_ver, int) or cat_ver < 1:
        raise CatalogSecurityError(
            f"Catalog version must be a positive integer, got: {cat_ver!r}"
        )

    highest_seen = get_highest_seen_catalog_version(state_path)
    effective_min = max(min_version or 1, highest_seen)
    if cat_ver < effective_min:
        raise CatalogSecurityError(
            f"Catalog version rollback or below minimum ({cat_ver} < {effective_min})"
        )

    # 5. Catalog Freshness Check (90 days, Finding CD)
    issued_raw = catalog_data["issued_utc"]
    if not isinstance(issued_raw, str):
        raise CatalogSecurityError("Catalog issued_utc must be an ISO-8601 string")

    if enforce_freshness:
        try:
            # Parse ISO-8601 timestamp (support trailing 'Z' or offset)
            clean_ts = issued_raw.replace("Z", "+00:00")
            issued_dt = datetime.datetime.fromisoformat(clean_ts)
            now_dt = datetime.datetime.now(datetime.UTC)
            age_seconds = (now_dt - issued_dt).total_seconds()
            max_age_seconds = 90 * 86400  # 90 days (Finding CD, D20)
            if age_seconds > max_age_seconds:
                days = age_seconds / 86400
                raise CatalogSecurityError(
                    f"Catalog has expired ({days:.1f} days old; maximum freshness is 90 days per policy D20). "
                    "Please download an updated signed catalog from the official HUGUR releases repository."
                )
            if age_seconds < -86400:  # Clock skew beyond 24h into future
                raise CatalogSecurityError("Catalog issued_utc is in the future")
        except ValueError as ve:
            raise CatalogSecurityError(f"Malformed issued_utc timestamp: {ve}") from ve

    # 6. Optional Publisher Block Validation (Finding CL)
    # Allows certificate rotation for external binaries (Ollama) via signed catalog
    publisher = catalog_data.get("publisher")
    if publisher is not None:
        if not isinstance(publisher, dict):
            raise CatalogSecurityError(
                "Catalog 'publisher' field must be an object if present"
            )
        subj = publisher.get("subject")
        if subj is not None and (not isinstance(subj, str) or not subj.strip()):
            raise CatalogSecurityError(
                "Catalog publisher 'subject' must be a non-empty string"
            )
        tprints = publisher.get("thumbprints")
        if tprints is not None:
            if not isinstance(tprints, list) or len(tprints) == 0:
                raise CatalogSecurityError(
                    "Catalog publisher 'thumbprints' must be a non-empty list of hex strings"
                )
            for tp in tprints:
                if not isinstance(tp, str) or not tp.strip():
                    raise CatalogSecurityError(
                        f"Invalid thumbprint in publisher block: {tp!r}"
                    )

    # 7. Strict Model Schema Validation (Finding CD2)
    models = catalog_data["models"]
    if not isinstance(models, list) or len(models) == 0:
        raise CatalogSecurityError("Catalog 'models' list must be non-empty")

    seen_ids = set()
    id_pattern = re.compile(r"^[a-z0-9_.-]+:[a-z0-9_.-]+$")
    digest_pattern = re.compile(r"^sha256:[0-9a-f]{64}$")

    for idx, m in enumerate(models):
        if not isinstance(m, dict):
            raise CatalogSecurityError(f"Model entry #{idx} is not an object")

        mid = m.get("id")
        if not mid or not isinstance(mid, str) or not id_pattern.match(mid):
            raise CatalogSecurityError(f"Model #{idx} invalid or missing id: {mid!r}")

        if mid in seen_ids:
            raise CatalogSecurityError(f"Duplicate model id in catalog: {mid!r}")
        seen_ids.add(mid)

        dl_bytes = m.get("download_bytes")
        if not isinstance(dl_bytes, int) or dl_bytes <= 0:
            raise CatalogSecurityError(
                f"Model {mid} download_bytes must be a positive int, got: {dl_bytes!r}"
            )

        disk_bytes = m.get("disk_bytes")
        if not isinstance(disk_bytes, int) or disk_bytes <= 0:
            raise CatalogSecurityError(
                f"Model {mid} disk_bytes must be a positive int, got: {disk_bytes!r}"
            )

        min_ram = m.get("min_ram_mb")
        if not isinstance(min_ram, (int, float)) or min_ram <= 0:
            raise CatalogSecurityError(
                f"Model {mid} min_ram_mb must be positive, got: {min_ram!r}"
            )

        digest = m.get("registry_manifest_digest")
        if (
            not digest
            or not isinstance(digest, str)
            or not digest_pattern.match(digest)
        ):
            raise CatalogSecurityError(
                f"Model {mid} invalid registry_manifest_digest: {digest!r}"
            )

        lic = m.get("license")
        if not isinstance(lic, dict):
            raise CatalogSecurityError(f"Model {mid} missing license object")
        if lic.get("license_status") not in ("verified", "unverified"):
            raise CatalogSecurityError(
                f"Model {mid} license_status must be 'verified' or 'unverified'"
            )

    # 7. Signature verification
    sig_hex = catalog_data["signature"]
    if not sig_hex or not isinstance(sig_hex, str):
        raise CatalogSecurityError("Catalog signature is empty or non-string")

    canonical_bytes = canonical_json_bytes(catalog_data)
    keys = trust_keys or load_trust_keys()
    active_keys = [k for k in keys if not k.get("revoked", False)]

    if not active_keys:
        raise CatalogSecurityError(
            "No active unrevoked trust keys available for catalog verification"
        )

    if ed25519_ref is None:
        raise CatalogSecurityError(
            "ed25519_ref module unavailable; cannot verify catalog signature"
        )

    try:
        sig_bytes = bytes.fromhex(sig_hex)
    except ValueError:
        raise CatalogSecurityError("Invalid hex signature in catalog") from None

    verified = False
    for key_entry in active_keys:
        pub_hex = key_entry.get("public_hex", "")
        try:
            pub_bytes = bytes.fromhex(pub_hex)
            if ed25519_ref.verify(pub_bytes, canonical_bytes, sig_bytes):
                verified = True
                break
        except Exception as exc:
            logger.debug("Skipping key candidate during verification: %s", exc)
            continue

    if not verified:
        raise CatalogSecurityError(
            "Catalog Ed25519 signature verification failed against trust root"
        )

    # On successful verification, record highest seen version
    record_catalog_version(cat_ver, state_path)

    return catalog_data


def load_and_verify_catalog(
    catalog_path: Path | str | None = None,
    min_version: int | None = None,
    state_path: Path | str | None = None,
    trust_keys: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], Path]:
    """
    Loads and verifies a catalog file (Milestone P6, Findings EF & EH).

    Rules enforced:
      1. Default path: DEFAULT_CATALOG_PATH = MODULE_DIR / "catalog.json".
         PAI_DIR or any other environment variable does NOT alter this path.
      2. Bundled exemption: if the resolved path equals DEFAULT_CATALOG_PATH.resolve(),
         the 90-day freshness rule is exempt (Option A).
      3. External enforcement: if catalog_path points to any other file (even an external copy
         of the bundled catalog), the 90-day freshness rule is strictly enforced.
      4. Integrity & Replay: Monotonic catalog_version checks and Ed25519 signature checks
         are strictly enforced for both bundled and external catalogs.
    """
    if catalog_path is not None:
        target_path = Path(catalog_path).resolve()
        is_bundled = target_path == DEFAULT_CATALOG_PATH.resolve()
    else:
        target_path = DEFAULT_CATALOG_PATH.resolve()
        is_bundled = True

    if not target_path.is_file():
        raise FileNotFoundError(f"Catalog file not found at {target_path}")

    cat_data = json.loads(target_path.read_text(encoding="utf-8"))
    verified = verify_catalog_payload(
        cat_data,
        trust_keys=trust_keys,
        min_version=min_version,
        state_path=state_path,
        enforce_freshness=(not is_bundled),
    )
    return verified, target_path


# -----------------------------------------------------------------------------
# Fit Rules & Recommendations (§5, Finding CE)
# -----------------------------------------------------------------------------
@dataclass
class ModelFitReport:
    model_id: str
    display_name: str
    family: str
    tasks: list[str]
    download_bytes: int
    disk_bytes: int
    license_status: str
    fits_disk: bool
    disk_required_bytes: int
    fits_gpu: str  # "full", "partial", "cpu"
    fits_ram: bool
    is_preselected: bool
    gpu_estimate_note: str = (
        "GPU tier and 512 MB context allowance are estimates based on model size"
    )
    measured: bool = False
    rejection_reasons: list[str] = field(default_factory=list)


def evaluate_model_fit(
    model: dict[str, Any],
    survey: HardwareProfile,
    current_selected_disk_bytes: int = 0,
) -> ModelFitReport:
    """
    Evaluates fit rules for a single candidate model:
      - Disk rule: free space >= (1.25 * total_selected_size) + 2 GB safety margin.
      - GPU rule (estimate): weights + 512 MB context allowance <= 85% VRAM is 'full';
        86-120% is 'partial'; otherwise 'cpu'. Labeled explicitly as estimate.
      - RAM rule: evaluated against available RAM at survey time (survey.avail_ram_mb)
        with 2048 MB system stability reserve.
      - Pre-selection rule: Preselect ONLY "full" tier GPU fit (never "partial"),
        verified license, and no resource rejections.
    """
    model_id = model.get("id", "")
    family = model.get("family", "")
    tasks = model.get("tasks", [])
    dl_bytes = model.get("download_bytes", 0)
    disk_bytes = model.get("disk_bytes", dl_bytes)
    min_ram_mb = model.get("min_ram_mb", 2048)
    lic = model.get("license", {})
    lic_status = lic.get("license_status", "unverified")

    rejections: list[str] = []

    # 1. Disk rule: free space must be >= 1.25 * (chosen + model) + 2 GB safety margin
    required_disk_bytes = int(1.25 * (current_selected_disk_bytes + disk_bytes)) + (
        2 * 1024 * 1024 * 1024
    )
    fits_disk = survey.free_disk_bytes >= required_disk_bytes
    if not fits_disk:
        deficit_mb = round(
            (required_disk_bytes - survey.free_disk_bytes) / (1024 * 1024), 1
        )
        rejections.append(
            f"INSUFFICIENT_DISK: Free space on {survey.model_drive} ({round(survey.free_disk_bytes / (1024**3), 2)} GB) "
            f"below rule requirement ({round(required_disk_bytes / (1024**3), 2)} GB; deficit {deficit_mb} MB)"
        )

    # 2. GPU rule (Estimates based on model size):
    # Footprint = disk weights + 512 MB context allowance
    footprint_mb = (disk_bytes / (1024 * 1024)) + 512.0
    if survey.dedicated_vram_mb > 0:
        full_limit = 0.85 * survey.dedicated_vram_mb
        partial_limit = 1.20 * survey.dedicated_vram_mb
        if footprint_mb <= full_limit:
            gpu_tier = "full"
        elif footprint_mb <= partial_limit:
            gpu_tier = "partial"
        else:
            gpu_tier = "cpu"
    else:
        gpu_tier = "cpu"

    # 3. RAM rule: Evaluated using available RAM at survey time with 2048 MB reserve (Finding CE, Finding DR)
    if survey.avail_ram_mb is None:
        fits_ram = False
        rejections.append(
            "RAM_UNKNOWN: Available RAM could not be surveyed; model preselection disabled"
        )
    else:
        system_reserve_mb = 2048.0
        usable_avail_ram_mb = survey.avail_ram_mb - system_reserve_mb
        fits_ram = usable_avail_ram_mb >= min_ram_mb
        if not fits_ram and gpu_tier != "full":
            rejections.append(
                f"INSUFFICIENT_RAM: Available RAM ({survey.avail_ram_mb:.1f} MB) with 2048 MB reserve "
                f"below model requirement ({min_ram_mb:.1f} MB)"
            )

    # 4. Pre-selection rule:
    # Must fit disk, must fit RAM, must have known RAM (Finding DR),
    # must be 'full' GPU offload (never 'partial' until measured),
    # must have verified license, and 0 rejection reasons.
    preselect = (
        fits_disk
        and fits_ram
        and (survey.avail_ram_mb is not None)
        and (gpu_tier == "full")
        and (lic_status == "verified")
        and (len(rejections) == 0)
    )

    return ModelFitReport(
        model_id=model_id,
        display_name=model.get("display_name", model_id),
        family=family,
        tasks=tasks,
        download_bytes=dl_bytes,
        disk_bytes=disk_bytes,
        license_status=lic_status,
        fits_disk=fits_disk,
        disk_required_bytes=required_disk_bytes,
        fits_gpu=gpu_tier,
        fits_ram=fits_ram,
        is_preselected=preselect,
        rejection_reasons=rejections,
    )


def plan_model_selection(
    catalog: dict[str, Any],
    survey: HardwareProfile,
) -> list[ModelFitReport]:
    """
    Evaluates fit across all models in catalog.
    Preselects one primary verified model (best fit for code/chat) and one small fallback if space permits.
    """
    models = catalog.get("models", [])
    reports: list[ModelFitReport] = []

    cum_disk = 0
    primary_selected = False
    fallback_selected = False

    for m in models:
        rep = evaluate_model_fit(m, survey, current_selected_disk_bytes=cum_disk)
        # Select at most 1 primary and 1 small fallback
        if rep.is_preselected:
            if not primary_selected and ("code" in rep.tasks or "chat" in rep.tasks):
                primary_selected = True
                cum_disk += rep.disk_bytes
            elif not fallback_selected and rep.disk_bytes < (3 * 1024 * 1024 * 1024):
                fallback_selected = True
                cum_disk += rep.disk_bytes
            else:
                rep.is_preselected = False
        reports.append(rep)

    return reports
