"""Unit tests for AssistantPresetStore reasoning_effort JSON export/import sync."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import desktop.bridge_server as bridge_server  # noqa: E402


class TestAssistantPresetReasoningEffortSync(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "assistant_presets.db"

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_export_and_import_reasoning_effort_create_overwrite_and_legacy_fallback(
        self,
    ):
        store = bridge_server.AssistantPresetStore(db_path=self.db_path)
        created = store.create_preset(
            {
                "name": "Deep Auditor",
                "description": "High-effort reasoning preset",
                "base_model": "llama3.2:latest",
                "system_prompt": "Audit thoroughly.",
                "reasoning_effort": "high",
            }
        )
        self.assertEqual(created["reasoning_effort"], "high")

        # 1. Export must include reasoning_effort
        exported = store.export_presets(preset_id=created["id"])
        self.assertIsNotNone(exported)
        self.assertEqual(len(exported["presets"]), 1)
        self.assertEqual(exported["presets"][0]["reasoning_effort"], "high")

        # 2. Create path on fresh store must persist reasoning_effort="high" in SQLite
        db_path_2 = Path(self.tmpdir.name) / "assistant_presets_imported.db"
        store2 = bridge_server.AssistantPresetStore(db_path=db_path_2)
        res_create = store2.import_presets(exported, conflict_mode="skip")
        self.assertEqual(res_create["created"], 1)
        self.assertEqual(res_create["presets"][0]["reasoning_effort"], "high")
        # Reload store from SQLite to confirm persistence
        store2_reloaded = bridge_server.AssistantPresetStore(db_path=db_path_2)
        persisted = store2_reloaded.get_preset(res_create["presets"][0]["id"])
        self.assertIsNotNone(persisted)
        self.assertEqual(persisted["reasoning_effort"], "high")

        # 3. Overwrite path must update reasoning_effort in SQLite
        low_preset = store2_reloaded.create_preset(
            {
                "name": "Overwrite Target",
                "system_prompt": "Old prompt",
                "reasoning_effort": "low",
            }
        )
        self.assertEqual(low_preset["reasoning_effort"], "low")
        res_overwrite = store2_reloaded.import_presets(
            {
                "presets": [
                    {
                        "name": "Overwrite Target",
                        "system_prompt": "New prompt",
                        "reasoning_effort": "high",
                    }
                ]
            },
            conflict_mode="overwrite",
        )
        self.assertEqual(res_overwrite["overwritten"], 1)
        self.assertEqual(res_overwrite["presets"][0]["reasoning_effort"], "high")
        store2_reloaded_after = bridge_server.AssistantPresetStore(db_path=db_path_2)
        overwritten_row = store2_reloaded_after.get_preset(low_preset["id"])
        self.assertIsNotNone(overwritten_row)
        self.assertEqual(overwritten_row["reasoning_effort"], "high")

        # 4. Legacy JSON without reasoning_effort and invalid negative controls default to "auto"
        res_legacy = store2_reloaded_after.import_presets(
            {
                "presets": [
                    {
                        "name": "Legacy Preset",
                        "system_prompt": "No reasoning field",
                    },
                    {
                        "name": "Invalid Effort Preset",
                        "system_prompt": "Bad reasoning value",
                        "reasoning_effort": "extreme_invalid_mode",
                    },
                ]
            },
            conflict_mode="skip",
        )
        self.assertEqual(res_legacy["created"], 2)
        by_name = {p["name"]: p for p in store2_reloaded_after.list_presets()}
        self.assertEqual(by_name["Legacy Preset"]["reasoning_effort"], "auto")
        self.assertEqual(by_name["Invalid Effort Preset"]["reasoning_effort"], "auto")


if __name__ == "__main__":
    unittest.main()
