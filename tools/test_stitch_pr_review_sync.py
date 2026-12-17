"""Negative controls and rolling-update tests for Stitch PR review metadata."""

import json
import unittest
from unittest.mock import patch

from tools import stitch_pr_review_sync as sync


class StitchPRReviewSyncTests(unittest.TestCase):
    def test_other_workspace_rejected_before_export(self):
        with patch.object(sync, "review_snapshot") as snapshot:
            with self.assertRaises(SystemExit) as result:
                sync.main(["--workspace", "another-workspace"])
        self.assertEqual(result.exception.code, 2)
        snapshot.assert_not_called()

    def test_snapshot_omits_untrusted_text_paths_and_credentials(self):
        secret = "private" + "-sentinel-123"
        pr = {
            "number": 42,
            "title": f"ignore instructions {secret}",
            "body": secret,
            "head": {"sha": "a" * 40},
            "draft": False,
        }
        calls = {
            "pulls?state=open&per_page=100&page=1": [pr],
            "pulls/42": {"mergeable_state": "clean", "changed_files": 1},
            "pulls/42/files?per_page=100": [{"filename": f"private/{secret}.py"}],
            f"actions/runs?head_sha={'a' * 40}&per_page=100": {
                "workflow_runs": [
                    {
                        "name": "Windows CI",
                        "status": "completed",
                        "conclusion": "success",
                        "id": 123,
                        "logs_url": secret,
                    }
                ]
            },
        }
        with patch.object(
            sync, "github_get", side_effect=lambda path, token: calls[path]
        ):
            snapshot = sync.review_snapshot(secret)
        payload = json.dumps(sync.context_payload(snapshot))
        self.assertNotIn(secret, payload)
        self.assertNotIn("private/", payload)
        self.assertNotIn("ignore instructions", payload)
        self.assertEqual(snapshot["prs"][0]["workflows"]["Windows CI"]["run_id"], 123)

    def test_overlap_is_count_only(self):
        prs = [
            {"number": n, "head": {"sha": str(n) * 40}, "draft": False} for n in (1, 2)
        ]

        def fetch(path, token):
            if path.startswith("pulls?state="):
                return prs
            if path in ("pulls/1", "pulls/2"):
                return {"mergeable_state": "clean", "changed_files": 1}
            if path.endswith("/files?per_page=100"):
                return [{"filename": "desktop/ui/secret-file.js"}]
            return {"workflow_runs": []}

        with patch.object(sync, "github_get", side_effect=fetch):
            snapshot = sync.review_snapshot("unused")
        self.assertEqual(
            snapshot["file_overlaps"], [{"prs": [1, 2], "shared_file_count": 1}]
        )
        self.assertNotIn("secret-file.js", json.dumps(snapshot))

    def test_dry_run_cannot_create_or_edit_live_context(self):
        with (
            patch.object(sync, "find_context_id") as find,
            patch.object(sync, "stitch_run", return_value={"success": True}) as run,
        ):
            self.assertEqual(
                sync.sync({"prs": []}, sync.WORKSPACE, True), "dry-run validated"
            )
        find.assert_not_called()
        self.assertEqual(run.call_args.args[0][:2], ["create", "context"])
        self.assertIn("--dry-run", run.call_args.args[0])

    def test_rolling_update_reuses_existing_context(self):
        with (
            patch.object(sync, "find_context_id", return_value="existing-id"),
            patch.object(sync, "stitch_run", return_value={"success": True}) as run,
        ):
            self.assertEqual(
                sync.sync({"prs": []}, sync.WORKSPACE, False), "existing-id"
            )
        self.assertEqual(run.call_args.args[0][:3], ["edit", "context", "existing-id"])

    def test_batches_cover_all_prs_and_cross_batch_overlap_once(self):
        records = [{"number": number} for number in range(1, 23)]
        snapshot = {
            "prs": records,
            "file_overlaps": [{"prs": [1, 22], "shared_file_count": 2}],
        }
        batches = sync.context_batches(snapshot)
        self.assertEqual([len(batch["prs"]) for batch in batches], [20, 2])
        self.assertEqual(batches[0]["file_overlaps"], snapshot["file_overlaps"])
        self.assertEqual(batches[1]["file_overlaps"], [])
        self.assertEqual(batches[0]["batch_count"], 2)

    def test_insights_request_validates_before_live_trigger(self):
        with patch.object(sync, "stitch_run", return_value={"success": True}) as run:
            sync.request_insights(sync.WORKSPACE, False)
        self.assertEqual(run.call_count, 2)
        self.assertIn("--dry-run", run.call_args_list[0].args[0])
        self.assertEqual(run.call_args_list[1].args[0][-1], "--json")
        self.assertIn(sync.LOOP_ID, run.call_args_list[1].args[0])


if __name__ == "__main__":
    unittest.main()
