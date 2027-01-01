"""Unit tests for /api/skills/update tag persistence and non-scan error contracts."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import desktop.bridge.routes.agents as agents_routes
import desktop.bridge_server as bridge_server
from desktop.bridge.router import RouteContext
from research.plugin_manager import PluginBundleManager
from research.skill_learner import SkillDistiller


class _RecordingHandler(bridge_server.PAIBridgeHandler):
    """Minimal PAIBridgeHandler double that captures JSON status and payloads."""

    def __init__(self) -> None:
        self.responses: list[tuple[int, dict[str, Any]]] = []

    def _send_json(self, data: Any, status: int = 200) -> None:
        self.responses.append((status, data))


class TestSkillUpdateTags(unittest.TestCase):
    """Verify /api/skills/update persists submitted tags and preserves fallback semantics."""

    def _make_managers(self, tmpdir: str) -> tuple[PluginBundleManager, SkillDistiller]:
        root = Path(tmpdir)
        pm = PluginBundleManager(
            plugins_json_path=root / "plugins.json",
            bundles_dir=root / "plugins",
        )
        sl = SkillDistiller(plugin_mgr=pm)
        return pm, sl

    def _run_update(
        self,
        body: dict[str, Any],
        pm: PluginBundleManager,
        sl: SkillDistiller,
    ) -> tuple[int, dict[str, Any]]:
        handler = _RecordingHandler()
        ctx = RouteContext(
            method="POST",
            path="/api/skills/update",
            query_params={},
            body=body,
        )
        with (
            mock.patch.object(agents_routes, "_ensure_agency_presets_seeded_once"),
            mock.patch.object(agents_routes, "_plugin_mgr", pm),
            mock.patch.object(agents_routes, "_skill_learner", sl),
            mock.patch.object(agents_routes, "load_plugins_list", return_value=[]),
        ):
            agents_routes.post_skills_update(handler, ctx)
        self.assertEqual(len(handler.responses), 1)
        return handler.responses[0]

    def test_update_persists_submitted_tags_and_falls_back_when_omitted(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            pm, sl = self._make_managers(tmpdir)

            initial = sl.save_distilled_skill(
                name="FastAPI Service Bootstrap",
                slug="fastapi-bootstrap",
                description="Use when scaffolding a FastAPI service.",
                skill_md="# FastAPI Service Bootstrap\n1. Create app/main.py.\n2. Run pytest.",
                category="Workflow Skill",
                tags=["python", "initial"],
                scope="global",
            )
            self.assertTrue(initial.get("success"))
            sid = initial["skill"]["id"]

            # 1. Updating with an explicit tags list persists the new tags.
            status, payload = self._run_update(
                {
                    "id": sid,
                    "name": "FastAPI Service Bootstrap",
                    "slug": "fastapi-bootstrap",
                    "description": "Use when scaffolding a FastAPI service.",
                    "skill_md": "# FastAPI Service Bootstrap\n1. Create app/main.py.\n2. Add healthz.",
                    "category": "Workflow Skill",
                    "tags": ["python", "fastapi", "bootstrap", "api"],
                    "scope": "global",
                },
                pm,
                sl,
            )
            self.assertEqual(status, 200)
            self.assertTrue(payload.get("success"))
            self.assertEqual(
                payload["skill"]["tags"], ["python", "fastapi", "bootstrap", "api"]
            )

            reopened = pm.read_skill_bundle_detail(sid, include_external=True)
            self.assertIsNotNone(reopened)
            assert reopened is not None
            self.assertEqual(
                reopened.get("tags"), ["python", "fastapi", "bootstrap", "api"]
            )

            # 2. Omitting "tags" falls back to existing tags without losing them.
            status2, payload2 = self._run_update(
                {
                    "id": sid,
                    "skill_md": "# FastAPI Service Bootstrap\n1. Create app/main.py.\n2. Add tests.",
                    "scope": "global",
                },
                pm,
                sl,
            )
            self.assertEqual(status2, 200)
            self.assertTrue(payload2.get("success"))
            self.assertEqual(
                payload2["skill"]["tags"], ["python", "fastapi", "bootstrap", "api"]
            )

    def test_update_returns_non_scan_errors_for_missing_project_or_skill(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            pm, sl = self._make_managers(tmpdir)

            status_400, payload_400 = self._run_update(
                {
                    "id": "any_skill",
                    "skill_md": "# Test",
                    "scope": "project",
                    "project_path": "",
                },
                pm,
                sl,
            )
            self.assertEqual(status_400, 400)
            self.assertFalse(payload_400.get("success"))
            self.assertNotIn("scan", payload_400)
            self.assertTrue(payload_400.get("error"))

            status_404, payload_404 = self._run_update(
                {
                    "id": "nonexistent_skill_id",
                    "skill_md": "# Test",
                    "scope": "global",
                },
                pm,
                sl,
            )
            self.assertEqual(status_404, 404)
            self.assertFalse(payload_404.get("success"))
            self.assertNotIn("scan", payload_404)
            self.assertIn("not found", str(payload_404.get("error") or "").lower())


if __name__ == "__main__":
    unittest.main()
