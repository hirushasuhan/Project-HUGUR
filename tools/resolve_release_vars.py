#!/usr/bin/env python3
"""Resolve GitHub Release workflow metadata safely from environment variables.

Reads workflow_dispatch inputs or tag push refs strictly from environment
variables (never inline expression interpolation) and writes outputs to
GITHUB_OUTPUT using randomized heredoc delimiters for multiline-safe fields.
"""

from __future__ import annotations

import os
import re
import secrets
import sys
from typing import Dict, Mapping, TextIO

PRERELEASE_RE = re.compile(r"(beta|rc|preview|alpha)", re.IGNORECASE)
ALLOWED_CHANNELS = {"stable", "beta"}
VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,63}$")


def _generate_delimiter(content: str) -> str:
    """Generate a randomized heredoc delimiter guaranteed not to appear in content."""
    while True:
        delim = f"HUGUR_EOF_{secrets.token_hex(16)}"
        if delim not in content:
            return delim


def _validate_single_line(name: str, value: str) -> str:
    if "\n" in value or "\r" in value:
        raise ValueError(f"{name} must be a single-line value without CR/LF characters")
    return value


def resolve_release_vars(env: Mapping[str, str]) -> Dict[str, str]:
    """Compute release metadata fields from workflow environment variables."""
    event_name = (env.get("RELEASE_EVENT_NAME") or env.get("GITHUB_EVENT_NAME") or "").strip()

    if event_name == "workflow_dispatch":
        raw_ver = (env.get("RELEASE_INPUT_VERSION") or "").strip()
        ver = _validate_single_line("VERSION", raw_ver.lstrip("vV"))
        chan = _validate_single_line("CHANNEL", (env.get("RELEASE_INPUT_CHANNEL") or "").strip().lower())
        raw_title = (env.get("RELEASE_INPUT_TITLE") or "").strip()
        title = _validate_single_line("TITLE", raw_title) if raw_title else f"HUGUR AI v{ver}"
        raw_notes = (env.get("RELEASE_INPUT_NOTES") or "").strip()
        notes = raw_notes or f"Automated release of HUGUR AI (formerly PAI) v{ver}."
    else:
        raw_tag = (env.get("RELEASE_REF_NAME") or env.get("GITHUB_REF_NAME") or "").strip()
        tag_clean = _validate_single_line("TAG", raw_tag)
        ver = tag_clean.lstrip("vV")
        chan = "beta" if PRERELEASE_RE.search(ver) else "stable"
        title = f"HUGUR AI v{ver}"
        notes = f"Automated release of HUGUR AI (formerly PAI) v{ver}."

    if not ver or not VERSION_RE.match(ver):
        raise ValueError(f"Invalid release version: {ver!r}")
    if chan not in ALLOWED_CHANNELS:
        raise ValueError(f"Invalid release channel {chan!r}; expected one of {sorted(ALLOWED_CHANNELS)}")

    is_pre = "true" if (chan == "beta" or bool(PRERELEASE_RE.search(ver))) else "false"
    tag = f"v{ver}"

    return {
        "VERSION": ver,
        "CHANNEL": chan,
        "IS_PRERELEASE": is_pre,
        "TITLE": title,
        "NOTES": notes,
        "TAG": tag,
    }


def write_github_outputs(outputs: Mapping[str, str], stream: TextIO) -> None:
    """Write key-value pairs to a GITHUB_OUTPUT stream safely.

    Multiline-capable fields (NOTES, TITLE) use a randomized heredoc delimiter
    to prevent output injection via embedded newlines or delimiter spoofing.
    """
    single_line_keys = ("VERSION", "CHANNEL", "IS_PRERELEASE", "TAG")
    for key in single_line_keys:
        val = _validate_single_line(key, outputs[key])
        stream.write(f"{key}={val}\n")

    for key in ("TITLE", "NOTES"):
        val = outputs[key]
        delim = _generate_delimiter(val)
        stream.write(f"{key}<<{delim}\n{val}\n{delim}\n")


def main() -> int:
    try:
        resolved = resolve_release_vars(os.environ)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8", newline="\n") as fh:
            write_github_outputs(resolved, fh)

    print(
        f"Configured Release: Version={resolved['VERSION']}, "
        f"Channel={resolved['CHANNEL']}, "
        f"IsPrerelease={resolved['IS_PRERELEASE']}, "
        f"Tag={resolved['TAG']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
