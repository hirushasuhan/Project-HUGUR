"""Cross-Language Conformance Suite & Differential Fuzz Harness facade."""

from __future__ import annotations

import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    _repo_root = str(Path(__file__).resolve().parent.parent)
    if _repo_root not in sys.path:
        sys.path = [_repo_root, *sys.path]
    from research.conformance import main as _direct_main  # noqa: PLW0406

    _direct_main()
    sys.exit(0)

# ruff: noqa: E402
import argparse as argparse
import json as json
import math as math
import os as os
import random as random
import subprocess as subprocess
import sys as sys
from typing import Any as Any

from research import ed25519_ref as ed25519_ref
from research._conformance_pkg import (
    fuzz as _sub_fuzz,
)
from research._conformance_pkg import (
    runner as _sub_runner,
)
from research._conformance_pkg import (
    vectors_core as _sub_vectors_core,
)
from research._conformance_pkg import (
    vectors_verify as _sub_vectors_verify,
)
from research._conformance_pkg.fuzz import (
    generate_fuzz_dataset as generate_fuzz_dataset,
)
from research._conformance_pkg.runner import (
    main as main,
)
from research._conformance_pkg.runner import (
    run_differential_test as run_differential_test,
)
from research._conformance_pkg.vectors_core import (
    HERE as HERE,
)
from research._conformance_pkg.vectors_core import (
    OUT_DIR as OUT_DIR,
)
from research._conformance_pkg.vectors_core import (
    URL_CASES as URL_CASES,
)
from research._conformance_pkg.vectors_core import (
    _encode_tier_battery as _encode_tier_battery,
)
from research._conformance_pkg.vectors_core import (
    decode_tier_float as decode_tier_float,
)
from research._conformance_pkg.vectors_core import (
    encode_tier_float as encode_tier_float,
)
from research._conformance_pkg.vectors_core import (
    evaluate_url as evaluate_url,
)
from research._conformance_pkg.vectors_core import (
    ingest_vectors as ingest_vectors,
)
from research._conformance_pkg.vectors_core import (
    tier_policy_vectors as tier_policy_vectors,
)
from research._conformance_pkg.vectors_core import (
    url_policy_vectors as url_policy_vectors,
)
from research._conformance_pkg.vectors_verify import (
    _build_nested_list_envelope as _build_nested_list_envelope,
)
from research._conformance_pkg.vectors_verify import (
    _build_nested_list_value as _build_nested_list_value,
)
from research._conformance_pkg.vectors_verify import (
    ed25519_vectors as ed25519_vectors,
)
from research._conformance_pkg.vectors_verify import (
    verify_loop_vectors as verify_loop_vectors,
)
from research._conformance_pkg.vectors_verify import (
    write_vectors as write_vectors,
)
from research._facade_utils import (
    enable_facade_patch_propagation as _enable_facade_sync,
)
from research.hardware_telemetry import HardwareTelemetry as HardwareTelemetry
from research.ingest import defang_envelope_markers as defang_envelope_markers
from research.ingest import get_ingest_limits as get_ingest_limits
from research.ingest import is_junk_dir as is_junk_dir
from research.ingest import is_secret_file as is_secret_file
from research.ingest import sanitize_header as sanitize_header
from research.ingest import sanitize_terminal_output as sanitize_terminal_output
from research.ingest import sanitize_text_content as sanitize_text_content
from research.ingest import scan_secret_content as scan_secret_content
from research.ingest import wrap_untrusted_envelope as wrap_untrusted_envelope
from research.net_guard import UrlRejected as UrlRejected
from research.net_guard import validate_url as validate_url
from research.value_codec import MAX_COLLECTION_LENGTH as MAX_COLLECTION_LENGTH
from research.value_codec import MAX_INT64 as MAX_INT64
from research.value_codec import MAX_RECURSION_DEPTH as MAX_RECURSION_DEPTH
from research.value_codec import MIN_INT64 as MIN_INT64
from research.value_codec import CodecError as CodecError
from research.value_codec import decode_envelope_json as decode_envelope_json
from research.value_codec import decode_value as decode_value
from research.value_codec import encode_value as encode_value
from research.value_codec import get_codec_policy as get_codec_policy
from research.verify_loop import (
    extract_example_assertions as extract_example_assertions,
)
from research.verify_loop import (
    format_authenticated_verdict_frame as format_authenticated_verdict_frame,
)
from research.verify_loop import verify_verdict_frame as verify_verdict_frame

_enable_facade_sync(
    __name__,
    (
        _sub_vectors_core,
        _sub_vectors_verify,
        _sub_fuzz,
        _sub_runner,
    ),
)

if __name__ == "__main__":
    main()
