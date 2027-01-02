#!/usr/bin/env python3
"""Unit tests for tools/prune_agents_scope.py."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401

from tools import prune_agents_scope


class TestPruneAgentsScope(unittest.TestCase):
    """Baseline unit tests for agent catalog scope pruning."""

    def test_is_in_scope_filters_out_of_scope_divisions_and_specific_ids(self) -> None:
        self.assertFalse(
            prune_agents_scope.is_in_scope({"id": "", "division": "engineering"})
        )
        self.assertFalse(
            prune_agents_scope.is_in_scope(
                {"id": "finance-analyst", "division": "finance"}
            )
        )
        self.assertFalse(
            prune_agents_scope.is_in_scope(
                {"id": "design-whimsy-injector", "division": "design"}
            )
        )
        self.assertFalse(
            prune_agents_scope.is_in_scope(
                {"id": "marketing-social-media", "division": "marketing"}
            )
        )
        self.assertTrue(
            prune_agents_scope.is_in_scope(
                {"id": "marketing-seo-specialist", "division": "marketing"}
            )
        )
        self.assertTrue(
            prune_agents_scope.is_in_scope(
                {
                    "id": "terminal-integration-specialist",
                    "division": "spatial-computing",
                }
            )
        )
        self.assertTrue(
            prune_agents_scope.is_in_scope(
                {"id": "support-analytics-reporter", "division": "support"}
            )
        )
        self.assertTrue(
            prune_agents_scope.is_in_scope(
                {"id": "engineering-code-reviewer", "division": "engineering"}
            )
        )

    def test_prune_catalog_reclassifies_kept_specialists_and_updates_counts(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="hugur-prune-scope-") as td:
            catalog_path = Path(td) / "agency_agents_catalog.json"
            payload = {
                "version": 1,
                "count": 5,
                "agents": [
                    {"id": "engineering-code-reviewer", "division": "engineering"},
                    {
                        "id": "terminal-integration-specialist",
                        "division": "spatial-computing",
                    },
                    {"id": "marketing-seo-specialist", "division": "marketing"},
                    {"id": "sales-outreach", "division": "sales"},
                    {"id": "design-whimsy-injector", "division": "design"},
                ],
            }
            catalog_path.write_text(json.dumps(payload), encoding="utf-8")

            stats = prune_agents_scope.prune_catalog(catalog_path)
            self.assertEqual(stats["before"], 5)
            self.assertEqual(stats["after"], 3)
            self.assertEqual(stats["removed"], 2)
            self.assertEqual(stats["divisions"], {"engineering": 2, "product": 1})

            written = json.loads(catalog_path.read_text(encoding="utf-8"))
            self.assertTrue(written["scope_pruned"])
            self.assertEqual(written["count"], 3)
            by_id = {a["id"]: a for a in written["agents"]}
            self.assertEqual(
                by_id["terminal-integration-specialist"]["division"], "engineering"
            )
            self.assertEqual(by_id["marketing-seo-specialist"]["division"], "product")
            self.assertNotIn("sales-outreach", by_id)
            self.assertNotIn("design-whimsy-injector", by_id)


if __name__ == "__main__":
    unittest.main()
