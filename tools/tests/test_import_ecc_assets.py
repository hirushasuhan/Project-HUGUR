#!/usr/bin/env python3
"""Unit tests for tools/import_ecc_assets.py."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401

from tools import import_ecc_assets


class TestImportEccAssets(unittest.TestCase):
    """Baseline unit tests for ECC agent, skill, and command importing."""

    def test_parse_frontmatter_extracts_metadata_and_body(self) -> None:
        md = (
            "\ufeff---\n"
            'title: "API Architect"\n'
            "description: 'Designs local APIs'\n"
            "- ignored-list-item\n"
            "---\n"
            "# Heading\nBody text.\n"
        )
        meta, body = import_ecc_assets._parse_frontmatter(md)
        self.assertEqual(meta["title"], "API Architect")
        self.assertEqual(meta["description"], "Designs local APIs")
        self.assertEqual(body, "# Heading\nBody text.")

        plain_meta, plain_body = import_ecc_assets._parse_frontmatter("No frontmatter")
        self.assertEqual(plain_meta, {})
        self.assertEqual(plain_body, "No frontmatter")

    def test_sanitize_text_redacts_example_tokens_and_banned_claims(self) -> None:
        fake_token = "sk-" + "abcDEF1234567890"
        banned_claim = "100%" + " secure"
        sanitized = import_ecc_assets._sanitize_text(
            f"Use {fake_token} for {banned_claim} operation."
        )
        self.assertNotIn(fake_token, sanitized)
        self.assertIn("<EXAMPLE_TOKEN_REDACTED>", sanitized)
        self.assertIn("defense-in-depth verified", sanitized)

    def test_infer_division_and_slug_to_title(self) -> None:
        self.assertEqual(
            import_ecc_assets._infer_division("security-audit", "auth review"),
            ("security", "qa"),
        )
        self.assertEqual(
            import_ecc_assets._infer_division("e2e-runner", "runs tests"),
            ("testing", "qa"),
        )
        self.assertEqual(
            import_ecc_assets._slug_to_title("tdd-api-reviewer"),
            "TDD API Reviewer",
        )

    def test_import_ecc_merges_overlapping_and_compiles_catalogs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hugur-ecc-test-") as td:
            root = Path(td)
            tmp_research = root / "research"
            tmp_research.mkdir(parents=True)
            ecc_root = root / "ecc"
            (ecc_root / "agents").mkdir(parents=True)
            (ecc_root / "skills" / "clean-workflow").mkdir(parents=True)
            (ecc_root / "commands").mkdir(parents=True)

            # Seed existing agency catalog with a merge target
            seed_catalog = {
                "version": 1,
                "count": 1,
                "agents": [
                    {
                        "id": "engineering-code-reviewer",
                        "short_alias": "code-reviewer",
                        "name": "Code Reviewer",
                        "division": "engineering",
                        "tags": ["review"],
                        "system_prompt": "Base reviewer prompt.",
                    }
                ],
            }
            (tmp_research / "agency_agents_catalog.json").write_text(
                json.dumps(seed_catalog), encoding="utf-8"
            )

            # Overlapping agent -> merges into engineering-code-reviewer
            (ecc_root / "agents" / "code-reviewer.md").write_text(
                "---\ndescription: Reviews PR diffs\n---\nCheck edge cases.\n",
                encoding="utf-8",
            )
            # New in-scope agent -> added as ecc-build-debugger
            (ecc_root / "agents" / "build-debugger.md").write_text(
                "---\ntitle: Build Debugger\ndescription: Fixes build errors\n---\nInspect logs.\n",
                encoding="utf-8",
            )
            # Skill
            (ecc_root / "skills" / "clean-workflow" / "SKILL.md").write_text(
                "---\ndescription: Clean workflow checklist\n---\nRun tests before commit.\n",
                encoding="utf-8",
            )
            # Built-in colliding command ("help") and non-colliding command ("tdd-check")
            (ecc_root / "commands" / "help.md").write_text(
                "---\ndescription: Help override\n---\nShow help.\n",
                encoding="utf-8",
            )
            (ecc_root / "commands" / "tdd-check.md").write_text(
                "---\ndescription: Run TDD loop\n---\nWrite failing test first.\n",
                encoding="utf-8",
            )

            with patch.object(import_ecc_assets, "RESEARCH_DIR", tmp_research):
                stats = import_ecc_assets.import_ecc(ecc_root)

            self.assertEqual(stats["merged_agents"], 1)
            self.assertEqual(stats["added_agents"], 1)
            self.assertEqual(stats["total_agents"], 2)
            self.assertEqual(stats["skills"], 1)
            self.assertEqual(stats["commands"], 2)

            out_agents = json.loads(
                (tmp_research / "agency_agents_catalog.json").read_text(
                    encoding="utf-8"
                )
            )
            by_id = {a["id"]: a for a in out_agents["agents"]}
            self.assertIn("engineering-code-reviewer", by_id)
            self.assertIn(
                "### Merged ECC Specialist Guidance (code-reviewer)",
                by_id["engineering-code-reviewer"]["system_prompt"],
            )
            self.assertIn("ecc-build-debugger", by_id)

            out_cmds = json.loads(
                (tmp_research / "ecc_commands_catalog.json").read_text(encoding="utf-8")
            )
            cmds_by_id = {c["id"]: c for c in out_cmds["commands"]}
            # Built-in slash command must be namespaced to /ecc:help
            self.assertEqual(cmds_by_id["help"]["cmd"], "/ecc:help")
            self.assertEqual(cmds_by_id["tdd-check"]["cmd"], "/tdd-check")


if __name__ == "__main__":
    unittest.main()
