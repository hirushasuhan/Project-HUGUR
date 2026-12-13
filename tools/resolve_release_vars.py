#!/usr/bin/env python3
"""Resolve release metadata from environment variables and write to GITHUB_OUTPUT.

Reads untrusted workflow inputs exclusively from environment variables (avoiding
inline GitHub Actions `${{ ... }}` script interpolation) and writes multiline
outputs such as `NOTES` using a unique cryptographically random heredoc delimiter.
"""

from __future__ import annotations

import os
import re
import secrets
import sys
from typing import Dict, Mapping, TextIO

PRERELEASE_RE = re.compile(r"(beta|rc|preview|alpha)", re.IGNORECASE)
ALLOWED_CHANNELS = frozenset({"stable", "beta"})


def _reject_multiline(name: str, value: str) -> str:
    if "\n" in value or "\r" in value:
        raise ValueError(f"{name} must be a single line without CR/LF characters")
    return value


def resolve_release_metadata(env: Mapping[str, str]) -> Dict[str, str]:
    """Compute validated release metadata fields from workflow environment variables."""
    event_name = env.get("GITHUB_EVENT_NAME", "").strip()

    if event_name == "workflow_dispatch":
        ver = _reject_multiline("INPUT_VERSION", env.get("INPUT_VERSION", "").strip()).lstrip("vV")
        chan = _reject_multiline("INPUT_CHANNEL", env.get("INPUT_CHANNEL", "").strip())
        if chan not in ALLOWED_CHANNELS:
            raise ValueError(f"Unsupported release channel: {chan!r}")
        raw_title = env.get("INPUT_RELEASE_TITLE", "").strip()
        title = _reject_multiline("INPUT_RELEASE_TITLE", raw_title) if raw_title else f"HUGUR AI v{ver}"
        notes = env.get("INPUT_RELEASE_NOTES", "").strip() or (
            f"Automated release of HUGUR AI (formerly PAI) v{ver}."
        )
    else:
        tag = _reject_multiline("GITHUB_REF_NAME", env.get("GITHUB_REF_NAME", "").strip())
        ver = tag.lstrip("vV")
        chan = "beta" if PRERELEASE_RE.search(ver) else "stable"
        title = f"HUGUR AI v{ver}"
        notes = f"Automated release of HUGUR AI (formerly PAI) v{ver}."

    if not ver:
        raise ValueError("Resolved release version is empty")

    is_pre = "true" if (chan == "beta" or bool(PRERELEASE_RE.search(ver))) else "false"
    return {
        "VERSION": ver,
        "CHANNEL": chan,
        "IS_PRERELEASE": is_pre,
        "TITLE": title,
        "NOTES": notes,
        "TAG": f"v{ver}",
    }


def write_github_outputs(stream: TextIO, outputs: Mapping[str, str]) -> None:
    """Write outputs to GITHUB_OUTPUT, using a unique heredoc delimiter for NOTES."""
    for key, value in outputs.items():
        if key == "NOTES" or "\n" in value or "\r" in value:
            delimiter = f"EOF_{secrets.token_hex(16)}"
            while delimiter in value:
                delimiter = f"EOF_{secrets.token_hex(16)}"
            stream.write(f"{key}<<{delimiter}\n{value}\n{delimiter}\n")
        else:
            stream.write(f"{key}={value}\n")


def main() -> int:
    metadata = resolve_release_metadata(os.environ)
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8", newline="\n") as fh:
            write_github_outputs(fh, metadata)

    print(
        f"Configured Release: Version={metadata['VERSION']}, "
        f"Channel={metadata['CHANNEL']}, "
        f"IsPrerelease={metadata['IS_PRERELEASE']}, "
        f"Tag={metadata['TAG']}"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
