#!/usr/bin/env python3
"""Unit and negative-control tests for tools/resolve_release_vars.py."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import resolve_release_vars as rrv  # noqa: E402


def parse_github_output(text: str) -> dict[str, str]:
    """Parse GITHUB_OUTPUT format supporting both key=value and key<<DELIM heredocs."""
    result: dict[str, str] = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if "<<" in line and (line.find("<<") < line.find("=") or "=" not in line):
            key, delim = line.split("<<", 1)
            i += 1
            body_lines: list[str] = []
            while i < len(lines) and lines[i] != delim:
                body_lines.append(lines[i])
                i += 1
            if i >= len(lines):
                raise AssertionError(f"Unterminated heredoc for {key!r} (delimiter {delim!r})")
            result[key] = "\n".join(body_lines)
        elif "=" in line:
            key, val = line.split("=", 1)
            result[key] = val
        i += 1
    return result


class TestResolveReleaseVars(unittest.TestCase):
    def test_tag_push_stable(self) -> None:
        res = rrv.resolve_release_vars(
            {
                "RELEASE_EVENT_NAME": "push",
                "RELEASE_REF_NAME": "v1.4.2",
            }
        )
        self.assertEqual(res["VERSION"], "1.4.2")
        self.assertEqual(res["CHANNEL"], "stable")
        self.assertEqual(res["IS_PRERELEASE"], "false")
        self.assertEqual(res["TAG"], "v1.4.2")
        self.assertEqual(res["TITLE"], "HUGUR AI v1.4.2")

    def test_tag_push_prerelease(self) -> None:
        res = rrv.resolve_release_vars(
            {
                "RELEASE_EVENT_NAME": "push",
                "RELEASE_REF_NAME": "v1.5.0-beta.1",
            }
        )
        self.assertEqual(res["VERSION"], "1.5.0-beta.1")
        self.assertEqual(res["CHANNEL"], "beta")
        self.assertEqual(res["IS_PRERELEASE"], "true")
        self.assertEqual(res["TAG"], "v1.5.0-beta.1")

    def test_workflow_dispatch_with_metacharacters_and_multiline_notes(self) -> None:
        hostile_notes = (
            "Release 'single quotes' and \"double quotes\" and '''triple quotes'''\n"
            "Shell payload: $(touch /tmp/pwned) `id` ; rm -rf / | cat /etc/passwd\n"
            "Fake output injection:\n"
            "TAG=v9.9.9\n"
            "EOF\n"
            "End of notes."
        )
        hostile_title = "HUGUR 'v1.5.0' $(whoami) `uname`"

        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "github_output.txt"
            env = os.environ.copy()
            env.update(
                {
                    "GITHUB_OUTPUT": str(out_file),
                    "RELEASE_EVENT_NAME": "workflow_dispatch",
                    "RELEASE_INPUT_VERSION": "v1.5.0",
                    "RELEASE_INPUT_CHANNEL": "stable",
                    "RELEASE_INPUT_TITLE": hostile_title,
                    "RELEASE_INPUT_NOTES": hostile_notes,
                }
            )
            proc = subprocess.run(
                [sys.executable, str(TOOLS_DIR / "resolve_release_vars.py")],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            raw_out = out_file.read_text(encoding="utf-8")
            parsed = parse_github_output(raw_out)

            self.assertEqual(parsed["VERSION"], "1.5.0")
            self.assertEqual(parsed["CHANNEL"], "stable")
            self.assertEqual(parsed["IS_PRERELEASE"], "false")
            self.assertEqual(parsed["TAG"], "v1.5.0")
            self.assertEqual(parsed["TITLE"], hostile_title)
            self.assertEqual(parsed["NOTES"], hostile_notes)
            # Confirm randomized heredoc delimiter was used for NOTES
            self.assertIn("NOTES<<HUGUR_EOF_", raw_out)

    def test_negative_control_rejects_newline_in_version(self) -> None:
        with self.assertRaises(ValueError):
            rrv.resolve_release_vars(
                {
                    "RELEASE_EVENT_NAME": "workflow_dispatch",
                    "RELEASE_INPUT_VERSION": "1.5.0\nIS_PRERELEASE=false",
                    "RELEASE_INPUT_CHANNEL": "stable",
                }
            )

    def test_negative_control_rejects_shell_chars_in_version(self) -> None:
        with self.assertRaises(ValueError):
            rrv.resolve_release_vars(
                {
                    "RELEASE_EVENT_NAME": "workflow_dispatch",
                    "RELEASE_INPUT_VERSION": "1.5.0;whoami",
                    "RELEASE_INPUT_CHANNEL": "stable",
                }
            )

    def test_negative_control_rejects_invalid_channel(self) -> None:
        with self.assertRaises(ValueError):
            rrv.resolve_release_vars(
                {
                    "RELEASE_EVENT_NAME": "workflow_dispatch",
                    "RELEASE_INPUT_VERSION": "1.5.0",
                    "RELEASE_INPUT_CHANNEL": "nightly",
                }
            )

    def test_negative_control_rejects_newline_in_title(self) -> None:
        with self.assertRaises(ValueError):
            rrv.resolve_release_vars(
                {
                    "RELEASE_EVENT_NAME": "workflow_dispatch",
                    "RELEASE_INPUT_VERSION": "1.5.0",
                    "RELEASE_INPUT_CHANNEL": "stable",
                    "RELEASE_INPUT_TITLE": "Title\nTAG=v0.0.0",
                }
            )


if __name__ == "__main__":
    unittest.main()
