"""Makes repo root and research/ importable when tests run via `cd research && python -m unittest`."""

import atexit
import os
import sys
import tempfile
from pathlib import Path

_RESEARCH_DIR = Path(__file__).resolve().parent.parent
_REPO_ROOT = _RESEARCH_DIR.parent
for _path in (str(_REPO_ROOT), str(_RESEARCH_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

# Isolate all tests from the persistent default shadow log
if (
    "PAI_SHADOW_LOG" not in os.environ
    and os.environ.get("PAI_DISABLE_TEST_LOG_ISOLATION") != "1"
):
    _test_log = os.path.join(
        tempfile.gettempdir(), f"pai_test_shadow_{os.getpid()}.jsonl"
    )
    os.environ["PAI_SHADOW_LOG"] = _test_log

    def _cleanup_test_shadow_log():
        try:
            if os.path.exists(_test_log):
                os.remove(_test_log)
        except OSError:
            pass

    atexit.register(_cleanup_test_shadow_log)

if (
    "PAI_TELEMETRY_SOURCE" not in os.environ
    and os.environ.get("PAI_DISABLE_TEST_LOG_ISOLATION") != "1"
):
    os.environ["PAI_TELEMETRY_SOURCE"] = "test"
