"""Negative controls for the optional Stitch metadata exporter."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import stitch_sync


class StitchSyncPrivacyTests(unittest.TestCase):
    def test_payload_excludes_local_file_content_and_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            private_value = "private" + "-sentinel-123"
            bridge_log = root / "bridge_server.log"
            bridge_log.write_text(private_value, encoding="utf-8")
            trace_dir = root / "traces"
            trace_dir.mkdir()
            (trace_dir / "private-session.json").write_text(
                private_value, encoding="utf-8"
            )
            (root / "sessions").mkdir()
            with (
                patch.object(stitch_sync, "PAI_HOME", root),
                patch.dict(
                    stitch_sync.FILES,
                    {"logs": (("bridge_server", bridge_log),)},
                ),
            ):
                payload = stitch_sync.build_context_payload("all")
            serialized = json.dumps(payload)
            self.assertNotIn(private_value, serialized)
            self.assertNotIn(str(root), serialized)
            self.assertNotIn("private-session.json", serialized)
            self.assertEqual(
                payload["data"]["streams"]["traces"]["traces"]["file_count"], 1
            )
            self.assertEqual(
                payload["data"]["streams"]["logs"]["files"][0]["size_bytes"],
                len(private_value),
            )

    def test_raw_upload_option_rejected(self):
        with self.assertRaises(SystemExit) as result:
            stitch_sync.main(["--upload-files"])
        self.assertEqual(result.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
