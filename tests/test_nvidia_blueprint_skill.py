"""Verify discovery and project isolation of the NVIDIA Blueprint pilot skill."""

import tempfile
import unittest
from pathlib import Path

from research.plugin_manager import PluginBundleManager, resolve_skill_slash_command


class NvidiaBlueprintSkillTest(unittest.TestCase):
    def test_workspace_skill_discovery_and_explicit_activation(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        command = "/skill nvidia-blueprint-research Compare local and hosted options"
        with tempfile.TemporaryDirectory() as temp:
            other_project = Path(temp)
            manager = PluginBundleManager(
                plugins_json_path=other_project / "plugins.json",
                bundles_dir=other_project / "plugins",
            )
            pilot = next(
                skill
                for skill in manager.load_workspace_skills(repo_root)
                if skill["slug"] == "nvidia-blueprint-research"
            )
            self.assertEqual(pilot["workspace_source"], ".hugur/skills")
            self.assertFalse(pilot["scan_blocked"], pilot["scan_findings"])
            self.assertEqual(pilot["level3_files"], [])

            activation = resolve_skill_slash_command(command, manager, str(repo_root))
            assert activation is not None
            self.assertEqual(activation["scope"], "project")
            self.assertEqual(
                activation["arguments"], "Compare local and hosted options"
            )
            self.assertIn("Deep Researcher Agent", activation["skill_prompt"])

            self.assertIsNone(resolve_skill_slash_command(command, manager))
            self.assertIsNone(
                resolve_skill_slash_command(command, manager, str(other_project))
            )
