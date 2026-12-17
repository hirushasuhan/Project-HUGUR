"""Offline positive and negative controls for the integration pilot."""

import copy
import json
import unittest
from unittest.mock import patch

import stitch_auto_merge as gate


HEAD = "a" * 40
MASTER = "b" * 40


def protection():
    return {
        "required_status_checks": {
            "strict": True,
            "checks": [{"context": name, "app_id": 15368} for name in gate.REQUIRED],
        },
        "required_pull_request_reviews": {
            "required_approving_review_count": 1,
            "dismiss_stale_reviews": True,
        },
        "enforce_admins": {"enabled": True},
        "required_conversation_resolution": {"enabled": True},
        "allow_force_pushes": {"enabled": False},
        "allow_deletions": {"enabled": False},
    }


def pr_and_files():
    return ({
        "state": "open", "draft": False, "user": {"login": gate.AUTHOR},
        "base": {"ref": "master", "sha": MASTER},
        "head": {"sha": HEAD, "repo": {"full_name": gate.REPO}},
        "mergeable": True, "mergeable_state": "clean", "changed_files": 1,
    }, [{
        "filename": "README.md", "status": "modified", "changes": 2,
        "additions": 1, "deletions": 1, "patch": "@@ -1 +1 @@\n-Old text\n+New text",
    }])


def comment(state):
    return {
        "user": {"login": gate.REVIEWER, "type": "Bot"},
        "body": "<!-- codex-pull-request-review-summary -->\n"
                f"<!-- codex-review-state:v1 {json.dumps(state)} -->",
    }


def review_state():
    return {name: {
        "commit_sha": HEAD, "status": "completed",
        "has_any_findings": False, "has_unresolved_findings": False,
    } for name in ("code_review", "security_review")}


class TestIntegrationGate(unittest.TestCase):
    @patch.object(gate, "pages")
    @patch.object(gate, "api")
    def test_environment_requires_master_only(self, api, pages):
        api.return_value = {"deployment_branch_policy": {
            "custom_branch_policies": True, "protected_branches": False,
        }}
        pages.return_value = [{"name": "master", "type": "branch"}]
        gate.validate_environment()
        pages.return_value.append({"name": "*", "type": "branch"})
        with self.assertRaises(gate.Blocked):
            gate.validate_environment()

    @patch.object(gate, "api")
    def test_symlink_is_blocked(self, api):
        api.side_effect = [{"tree": {"sha": MASTER}}, {
            "truncated": False, "tree": [
                {"path": "README.md", "mode": "120000", "type": "blob"}
            ],
        }]
        with self.assertRaises(gate.Blocked):
            gate.validate_file_modes(HEAD, {"README.md"})

    def test_protection_positive_and_missing_controls(self):
        gate.validate_protection(protection())
        for field in ("enforce_admins", "required_conversation_resolution",
                      "required_pull_request_reviews", "required_status_checks"):
            with self.subTest(field=field):
                data = protection()
                del data[field]
                with self.assertRaises(gate.Blocked):
                    gate.validate_protection(data)

    def test_scope_positive_and_negative(self):
        pr, files = pr_and_files()
        gate.validate_scope(pr, files, MASTER)
        for field, value in (("draft", True), ("mergeable_state", "blocked"),
                             ("user", {"login": "someone-else"})):
            with self.subTest(field=field):
                invalid = copy.deepcopy(pr)
                invalid[field] = value
                with self.assertRaises(gate.Blocked):
                    gate.validate_scope(invalid, files, MASTER)
        for field, value in (("filename", "desktop/ui/app.js"),
                             ("patch", "@@ -1 +1 @@\n-Old\n+<script>"),
                             ("deletions", 2)):
            with self.subTest(field=field):
                invalid = copy.deepcopy(files)
                invalid[0][field] = value
                with self.assertRaises(gate.Blocked):
                    gate.validate_scope(pr, invalid, MASTER)
        with self.assertRaises(gate.Blocked):
            gate.validate_scope(pr, files, HEAD)

    def test_review_requires_exact_clean_and_trusted_bot(self):
        gate.validate_codex([comment(review_state())], HEAD)
        for field, value in (("commit_sha", MASTER), ("status", "running"),
                             ("has_any_findings", True),
                             ("has_unresolved_findings", None)):
            with self.subTest(field=field):
                state = review_state()
                state["code_review"][field] = value
                with self.assertRaises(gate.Blocked):
                    gate.validate_codex([comment(state)], HEAD)
        spoof = comment(review_state())
        spoof["user"]["login"] = "someone-else"
        with self.assertRaises(gate.Blocked):
            gate.validate_codex([spoof], HEAD)

    def test_security_null_requires_receipt(self):
        state = review_state()
        state["security_review"]["has_any_findings"] = None
        with self.assertRaises(gate.Blocked):
            gate.validate_codex([comment(state)], HEAD)

    def test_missing_or_failed_check_blocks(self):
        for status in ("failure", "skipped", "cancelled", None):
            with self.subTest(status=status), self.assertRaises(gate.Blocked):
                gate.validate_checks([{
                    "name": "ci-gate", "app": {"id": 15368}, "head_sha": HEAD,
                    "status": "completed", "conclusion": status,
                }], {"ci-gate": 15368}, HEAD, MASTER, 1)
        with self.assertRaises(gate.Blocked):
            gate.validate_checks([], {"ci-gate": 15368}, HEAD, MASTER, 1)

    @patch.dict("os.environ", {"GITHUB_REPOSITORY": gate.REPO,
                               "GITHUB_REF": "refs/heads/other"})
    @patch.object(gate, "api")
    def test_untrusted_ref_never_calls_api(self, api):
        with self.assertRaises(gate.Blocked):
            gate.main()
        api.assert_not_called()


    @patch.dict("os.environ", {
        "GITHUB_REPOSITORY": gate.REPO, "GITHUB_REF": "refs/heads/master",
        "GITHUB_SHA": MASTER, "HUGUR_STITCH_AUTOMERGE_ENABLED": "false",
    })
    @patch.object(gate, "validate_environment")
    @patch.object(gate, "call")
    @patch.object(gate, "candidate", return_value=HEAD)
    @patch.object(gate, "pages", return_value=[
        {"number": 123, "draft": False, "user": {"login": gate.AUTHOR}}
    ])
    @patch.object(gate, "api")
    def test_dry_run_never_merges(self, api, pages, candidate, call, environment):
        api.side_effect = [
            {"allow_squash_merge": True}, protection(), {"commit": {"sha": MASTER}}
        ]
        gate.main()
        call.assert_not_called()
        candidate.assert_called_once()


if __name__ == "__main__":
    unittest.main()
