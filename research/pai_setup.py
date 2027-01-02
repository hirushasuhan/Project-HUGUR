"""PAI Setup, Signed Catalog Verification & Ollama Model Pull facade.

Delegates implementation to cohesive internal submodules under ``research._pai_setup_pkg``
while preserving full public and internal symbol compatibility on ``research.pai_setup``.
"""

from __future__ import annotations

import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    _repo_root = str(Path(__file__).resolve().parent.parent)
    if _repo_root not in sys.path:
        sys.path = [_repo_root, *sys.path]
    from research.pai_setup import main as _direct_main  # noqa: PLW0406

    sys.exit(_direct_main())

# ruff: noqa: E402
import argparse as argparse
import collections as collections
import datetime as datetime
import http as http
import http.client  # noqa: F401
import json as json
import logging as logging
import os as os
import re as re
import shutil as shutil
import subprocess as subprocess
import sys as sys
import threading as threading
import time as time
import urllib as urllib
import urllib.error  # noqa: F401
from dataclasses import asdict as asdict
from dataclasses import dataclass as dataclass
from dataclasses import field as field
from importlib.util import module_from_spec as module_from_spec
from importlib.util import spec_from_file_location as spec_from_file_location
from pathlib import Path as Path
from typing import Any as Any

from research import net_guard as net_guard
from research._facade_utils import (
    enable_facade_patch_propagation as _enable_facade_sync,
)
from research._pai_setup_pkg import catalog as _ps_catalog
from research._pai_setup_pkg import cli as _ps_cli
from research._pai_setup_pkg import hardware as _ps_hardware
from research._pai_setup_pkg import pull as _ps_pull
from research._pai_setup_pkg.catalog import (
    ModelFitReport as ModelFitReport,
)
from research._pai_setup_pkg.catalog import (
    canonical_json_bytes as canonical_json_bytes,
)
from research._pai_setup_pkg.catalog import (
    evaluate_model_fit as evaluate_model_fit,
)
from research._pai_setup_pkg.catalog import (
    get_catalog_state_path as get_catalog_state_path,
)
from research._pai_setup_pkg.catalog import (
    get_highest_seen_catalog_version as get_highest_seen_catalog_version,
)
from research._pai_setup_pkg.catalog import (
    load_and_verify_catalog as load_and_verify_catalog,
)
from research._pai_setup_pkg.catalog import (
    load_trust_keys as load_trust_keys,
)
from research._pai_setup_pkg.catalog import (
    plan_model_selection as plan_model_selection,
)
from research._pai_setup_pkg.catalog import (
    record_catalog_version as record_catalog_version,
)
from research._pai_setup_pkg.catalog import (
    verify_catalog_payload as verify_catalog_payload,
)
from research._pai_setup_pkg.cli import (
    build_setup_parser as build_setup_parser,
)
from research._pai_setup_pkg.cli import (
    main as main,
)
from research._pai_setup_pkg.cli import (
    run_setup as run_setup,
)
from research._pai_setup_pkg.hardware import (
    DEFAULT_CATALOG_PATH as DEFAULT_CATALOG_PATH,
)
from research._pai_setup_pkg.hardware import (
    MODULE_DIR as MODULE_DIR,
)
from research._pai_setup_pkg.hardware import (
    CatalogSecurityError as CatalogSecurityError,
)
from research._pai_setup_pkg.hardware import (
    DownloadCancelledError as DownloadCancelledError,
)
from research._pai_setup_pkg.hardware import (
    HardwareProfile as HardwareProfile,
)
from research._pai_setup_pkg.hardware import (
    ModelPullError as ModelPullError,
)
from research._pai_setup_pkg.hardware import (
    collect_hardware_survey as collect_hardware_survey,
)
from research._pai_setup_pkg.hardware import (
    ed25519_ref as ed25519_ref,
)
from research._pai_setup_pkg.hardware import (
    logger as logger,
)
from research._pai_setup_pkg.hardware import (
    probe_nvidia_smi_vram as probe_nvidia_smi_vram,
)
from research._pai_setup_pkg.hardware import (
    survey_cpu_windows as survey_cpu_windows,
)
from research._pai_setup_pkg.hardware import (
    survey_disk_free as survey_disk_free,
)
from research._pai_setup_pkg.hardware import (
    survey_gpu_windows as survey_gpu_windows,
)
from research._pai_setup_pkg.hardware import (
    survey_npu_windows as survey_npu_windows,
)
from research._pai_setup_pkg.hardware import (
    survey_ram_windows as survey_ram_windows,
)
from research._pai_setup_pkg.pull import (
    OLLAMA_DEFAULT_URL as OLLAMA_DEFAULT_URL,
)
from research._pai_setup_pkg.pull import (
    CancelToken as CancelToken,
)
from research._pai_setup_pkg.pull import (
    ConsoleProgressBar as ConsoleProgressBar,
)
from research._pai_setup_pkg.pull import (
    ProgressEmitter as ProgressEmitter,
)
from research._pai_setup_pkg.pull import (
    PullProgressTracker as PullProgressTracker,
)
from research._pai_setup_pkg.pull import (
    _sleep_with_cancel_check as _sleep_with_cancel_check,
)
from research._pai_setup_pkg.pull import (
    delete_ollama_model as delete_ollama_model,
)
from research._pai_setup_pkg.pull import (
    format_bytes_human as format_bytes_human,
)
from research._pai_setup_pkg.pull import (
    format_eta_human as format_eta_human,
)
from research._pai_setup_pkg.pull import (
    normalize_digest as normalize_digest,
)
from research._pai_setup_pkg.pull import (
    probe_ollama_daemon as probe_ollama_daemon,
)
from research._pai_setup_pkg.pull import (
    pull_model_stream as pull_model_stream,
)
from research._pai_setup_pkg.pull import (
    query_ollama_model_digest as query_ollama_model_digest,
)
from research.authenticode_verifier import (
    OLLAMA_EXPECTED_SUBJECT as OLLAMA_EXPECTED_SUBJECT,
)
from research.authenticode_verifier import (
    OLLAMA_EXPECTED_THUMBPRINT as OLLAMA_EXPECTED_THUMBPRINT,
)
from research.authenticode_verifier import (
    OllamaVerificationError as OllamaVerificationError,
)
from research.authenticode_verifier import SetupError as SetupError
from research.authenticode_verifier import (
    verify_authenticode_publisher as verify_authenticode_publisher,
)
from research.subprocess_win32 import no_window_kwargs as no_window_kwargs

_enable_facade_sync(
    __name__,
    (_ps_hardware, _ps_catalog, _ps_pull, _ps_cli),
    live_attrs={"ed25519_ref": _ps_hardware},
)

if __name__ == "__main__":
    raise SystemExit(main())
