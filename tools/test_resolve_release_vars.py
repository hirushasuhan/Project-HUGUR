#!/usr/bin/env python3
"""Unit tests for tools/resolve_release_vars.py."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.resolve_release_vars import resolve_release_metadata, write_github_outputs


def _parse_github_output(raw: str) -> dict[str, str]:
    """Parse GitHub Actions GITHUB_OUTPUT format (both key=value and heredoc)."""
    result: dict[str, str] = {}
    lines = raw.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if "<<" in line:
            key, delim = line.split("<<", 1)
            i += 1
            buf = []
            while i < len(lines) and lines[i] != delim:
                buf.append(lines[i])
                i += 1
            if i >= len(lines):
                raise AssertionError(f"Unterminated heredoc for {key}")
            result[key] = "\n".join(buf)
        elif "=" in line:
            key, val = line.split("=", 1)
            result[key] = val
        i += 1
    return result


class ResolveReleaseVarsTests(unittest.TestCase):
    def test_workflow_dispatch_multiline_markdown_and_special_chars(self) -> None:
        tricky_notes = (
            "## Highlights\n"
            "- Supports `$(whoami)` and '''triple quotes''' and \"double quotes\"\n"
            "- Handles $env:SECRET and %PATH%\n"
            "EOF\n"
            "IS_PRERELEASE=false\n"
            "TAG=v9.9.9"
        )
        env = {
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "INPUT_VERSION": "v1.4.0-beta.1",
            "INPUT_CHANNEL": "beta",
            "INPUT_RELEASE_TITLE": "HUGUR AI v1.4.0-beta.1 (Preview)",
            "INPUT_RELEASE_NOTES": tricky_notes,
        }
        meta = resolve_release_metadata(env)
        buf = io.StringIO()
        write_github_outputs(buf, meta)
        raw = buf.getvalue()

        # Verify NOTES uses heredoc syntax with a unique delimiter
        self.assertIn("NOTES<<EOF_", raw)
        parsed = _parse_github_output(raw)
        self.assertEqual(parsed["VERSION"], "1.4.0-beta.1")
        self.assertEqual(parsed["CHANNEL"], "beta")
        self.assertEqual(parsed["IS_PRERELEASE"], "true")
        self.assertEqual(parsed["TITLE"], "HUGUR AI v1.4.0-beta.1 (Preview)")
        self.assertEqual(parsed["TAG"], "v1.4.0-beta.1")
        self.assertEqual(parsed["NOTES"], tricky_notes)

    def test_tag_push_stable_and_beta(self) -> None:
        stable = resolve_release_metadata({
            "GITHUB_EVENT_NAME": "push",
            "GITHUB_REF_NAME": "v1.5.0",
        })
        self.assertEqual(stable["VERSION"], "1.5.0")
        self.assertEqual(stable["CHANNEL"], "stable")
        self.assertEqual(stable["IS_PRERELEASE"], "false")
        self.assertEqual(stable["TAG"], "v1.5.0")

        beta = resolve_release_metadata({
            "GITHUB_EVENT_NAME": "push",
            "GITHUB_REF_NAME": "v1.5.0-rc.2",
        })
        self.assertEqual(beta["VERSION"], "1.5.0-rc.2")
        self.assertEqual(beta["CHANNEL"], "beta")
        self.assertEqual(beta["IS_PRERELEASE"], "true")
        self.assertEqual(beta["TAG"], "v1.5.0-rc.2")

    def test_rejects_newline_injection_in_single_line_inputs(self) -> None:
        with self.assertRaises(ValueError):
            resolve_release_metadata({
                "GITHUB_EVENT_NAME": "workflow_dispatch",
                "INPUT_VERSION": "1.3.0\nTAG=v0.0.1",
                "INPUT_CHANNEL": "stable",
            })
        with self.assertRaises(ValueError):
            resolve_release_metadata({
                "GITHUB_EVENT_NAME": "workflow_dispatch",
                "INPUT_VERSION": "1.3.0",
                "INPUT_CHANNEL": "stable",
                "INPUT_RELEASE_TITLE": "Good\nIS_PRERELEASE=false",
            })


if __name__ == "__main__":
    unittest.main()
