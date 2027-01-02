#!/usr/bin/env python3
"""Unit tests and negative controls for tools/check_ruleset_drift.py."""

from __future__ import annotations

import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401
TOOLS_DIR = REPO_ROOT / "tools"

import apply_ruleset  # noqa: E402
import check_ruleset_drift as drift  # noqa: E402

SPEC_PATH = REPO_ROOT / ".github" / "rulesets" / "master-ci-gate.json"
SCRIPT_PATH = REPO_ROOT / "tools" / "check_ruleset_drift.py"
APPLY_SCRIPT_PATH = REPO_ROOT / "tools" / "apply_ruleset.py"


class TestCheckRulesetDrift(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))

    def _make_matching_live_ruleset(self) -> dict:
        live = copy.deepcopy(self.spec)
        live["id"] = 4242
        return live

    def _run_cli(
        self,
        live_payload: object | None,
        extra_args: list[str] | None = None,
        env_overrides: dict[str, str | None] | None = None,
    ) -> tuple[subprocess.CompletedProcess[str], str]:
        with tempfile.TemporaryDirectory() as tmpdir:
            summary_path = Path(tmpdir) / "summary.md"
            cmd = [sys.executable, str(SCRIPT_PATH), "--spec", str(SPEC_PATH)]
            if live_payload is not None:
                live_path = Path(tmpdir) / "live.json"
                live_path.write_text(json.dumps(live_payload), encoding="utf-8")
                cmd.extend(["--live-rulesets-file", str(live_path)])
            if extra_args:
                cmd.extend(extra_args)

            env = dict(os.environ)
            env["GITHUB_STEP_SUMMARY"] = str(summary_path)
            if env_overrides:
                for key, val in env_overrides.items():
                    if val is None:
                        env.pop(key, None)
                    else:
                        env[key] = val

            proc = subprocess.run(
                cmd,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            summary = (
                summary_path.read_text(encoding="utf-8")
                if summary_path.exists()
                else ""
            )
            return proc, summary

    def test_positive_control_matching_active_ruleset_passes(self) -> None:
        live = self._make_matching_live_ruleset()
        proc, summary = self._run_cli([live])
        self.assertEqual(
            proc.returncode,
            0,
            f"Expected pass, got stdout={proc.stdout!r} stderr={proc.stderr!r}",
        )
        self.assertIn("**Status:** PASS", proc.stdout)
        self.assertIn("**Status:** PASS", summary)

    def test_negative_control_empty_rulesets_fails(self) -> None:
        proc, summary = self._run_cli([])
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("No branch rulesets found", proc.stdout)
        self.assertIn("**Status:** FAIL", summary)

    def test_negative_control_omitted_desktop_ci_gate_fails(self) -> None:
        live = self._make_matching_live_ruleset()
        for rule in live["rules"]:
            if rule["type"] == "required_status_checks":
                rule["parameters"]["required_status_checks"] = [{"context": "ci-gate"}]
        proc, _ = self._run_cli([live])
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Desktop CI Gate", proc.stdout)

    def test_negative_control_omitted_ci_gate_fails(self) -> None:
        live = self._make_matching_live_ruleset()
        for rule in live["rules"]:
            if rule["type"] == "required_status_checks":
                rule["parameters"]["required_status_checks"] = [
                    {"context": "Desktop CI Gate"}
                ]
        proc, _ = self._run_cli([live])
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("ci-gate", proc.stdout)

    def test_negative_control_added_bypass_actor_fails(self) -> None:
        cases = (
            (
                "widened_bypass_mode",
                [
                    {
                        "actor_id": 5,
                        "actor_type": "RepositoryRole",
                        "bypass_mode": "always",
                    }
                ],
            ),
            (
                "extra_bypass_actor",
                [
                    {
                        "actor_id": 5,
                        "actor_type": "RepositoryRole",
                        "bypass_mode": "pull_request",
                    },
                    {
                        "actor_id": 2,
                        "actor_type": "RepositoryRole",
                        "bypass_mode": "pull_request",
                    },
                ],
            ),
            ("missing_expected_bypass_actor", []),
        )
        for label, bypass_actors in cases:
            with self.subTest(case=label):
                live = self._make_matching_live_ruleset()
                live["bypass_actors"] = bypass_actors
                proc, _ = self._run_cli([live])
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn("bypass_actors mismatch", proc.stdout)

        # Verify empty-spec fail-closed branch directly as well.
        empty_bypass_spec = copy.deepcopy(self.spec)
        empty_bypass_spec["bypass_actors"] = []
        live_with_actor = self._make_matching_live_ruleset()
        drifts = drift.compare_ruleset_against_spec(live_with_actor, empty_bypass_spec)
        self.assertTrue(
            any("bypass_actors must be empty" in item for item in drifts),
            f"Expected empty bypass_actors drift, got {drifts!r}",
        )

    def test_negative_control_inactive_enforcement_fails(self) -> None:
        for mode in ("evaluate", "disabled"):
            with self.subTest(enforcement=mode):
                live = self._make_matching_live_ruleset()
                live["enforcement"] = mode
                proc, _ = self._run_cli([live])
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn("enforcement mismatch", proc.stdout)

    def test_negative_control_missing_build_stage_ref_fails(self) -> None:
        live = self._make_matching_live_ruleset()
        live["conditions"]["ref_name"]["include"] = [
            "~DEFAULT_BRANCH",
            "refs/heads/master",
        ]
        proc, _ = self._run_cli([live])
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("refs/heads/build-stage", proc.stdout)

    def test_negative_control_excluded_protected_ref_fails(self) -> None:
        live = self._make_matching_live_ruleset()
        live["conditions"]["ref_name"]["exclude"] = ["refs/heads/build-stage"]
        proc, _ = self._run_cli([live])
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("ref_name.exclude", proc.stdout)

    def test_negative_control_disabled_review_or_strict_policy_fails(self) -> None:
        spec_pr = next(
            r["parameters"] for r in self.spec["rules"] if r["type"] == "pull_request"
        )
        for field in (
            "require_code_owner_review",
            "dismiss_stale_reviews_on_push",
            "require_last_push_approval",
            "required_review_thread_resolution",
        ):
            with self.subTest(field=field):
                live = self._make_matching_live_ruleset()
                for rule in live["rules"]:
                    if rule["type"] == "pull_request":
                        rule["parameters"][field] = not spec_pr[field]
                proc, _ = self._run_cli([live])
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(field, proc.stdout)

        with self.subTest(field="strict_required_status_checks_policy"):
            live = self._make_matching_live_ruleset()
            for rule in live["rules"]:
                if rule["type"] == "required_status_checks":
                    rule["parameters"]["strict_required_status_checks_policy"] = False
            proc, _ = self._run_cli([live])
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("strict_required_status_checks_policy", proc.stdout)

    def test_negative_control_active_legacy_branch_protection_fails(self) -> None:
        live = self._make_matching_live_ruleset()
        with tempfile.TemporaryDirectory() as tmpdir:
            legacy_path = Path(tmpdir) / "legacy.json"
            legacy_path.write_text(
                json.dumps(
                    {
                        "enforce_admins": {"enabled": False},
                        "required_status_checks": {"contexts": ["rust-core"]},
                    }
                ),
                encoding="utf-8",
            )
            proc, summary = self._run_cli(
                [live],
                extra_args=["--legacy-protection-file", str(legacy_path)],
            )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Legacy branch protection is still active", proc.stdout)
        self.assertIn("**Status:** FAIL", summary)

    def test_positive_control_absent_legacy_branch_protection_passes(self) -> None:
        live = self._make_matching_live_ruleset()
        with tempfile.TemporaryDirectory() as tmpdir:
            legacy_path = Path(tmpdir) / "legacy_absent.json"
            legacy_path.write_text("null", encoding="utf-8")
            proc, summary = self._run_cli(
                [live],
                extra_args=["--legacy-protection-file", str(legacy_path)],
            )
        self.assertEqual(
            proc.returncode,
            0,
            f"Expected pass when legacy protection is absent, got stdout={proc.stdout!r} stderr={proc.stderr!r}",
        )
        self.assertIn("**Status:** PASS", summary)

    def test_fetch_legacy_branch_protection_handles_404_200_and_error(self) -> None:
        err_404 = urllib.error.HTTPError(
            url="https://api.github.com/repos/o/r/branches/master/protection",
            code=404,
            msg="Not Found",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(b'{"message": "Branch not protected"}'),
        )
        with mock.patch("urllib.request.urlopen", side_effect=err_404):
            self.assertIsNone(drift.fetch_legacy_branch_protection("o/r", token="tok"))

        fake_resp = mock.MagicMock()
        fake_resp.read.return_value = b'{"enforce_admins": {"enabled": false}}'
        fake_resp.__enter__.return_value = fake_resp
        with mock.patch("urllib.request.urlopen", return_value=fake_resp):
            result = drift.fetch_legacy_branch_protection("o/r", token="tok")
            self.assertIsInstance(result, dict)
            assert result is not None
            self.assertIn("enforce_admins", result)

        err_500 = urllib.error.HTTPError(
            url="https://api.github.com/repos/o/r/branches/master/protection",
            code=500,
            msg="Internal Server Error",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(b"boom"),
        )
        with mock.patch("urllib.request.urlopen", side_effect=err_500):
            with self.assertRaises(RuntimeError):
                drift.fetch_legacy_branch_protection("o/r", token="tok")

    def test_negative_control_missing_deletion_or_non_fast_forward_rule_fails(
        self,
    ) -> None:
        for rule_type in ("deletion", "non_fast_forward"):
            with self.subTest(rule_type=rule_type):
                live = self._make_matching_live_ruleset()
                live["rules"] = [r for r in live["rules"] if r["type"] != rule_type]
                proc, _ = self._run_cli([live])
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(f"missing required rule: {rule_type!r}", proc.stdout)

    def test_negative_control_missing_token_fails_closed(self) -> None:
        proc, _ = self._run_cli(
            None,
            extra_args=["--repo", "hirushasuhan/Project-HUGUR"],
            env_overrides={"RULESET_AUDIT_TOKEN": None},
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("RULESET_AUDIT_TOKEN", proc.stderr)

    def test_api_base_url_validation_rejects_non_https_and_untrusted_host(self) -> None:
        with self.assertRaises(ValueError):
            drift._validate_api_base("http://api.github.com")
        with self.assertRaises(ValueError):
            drift._validate_api_base("https://evil.example.com")
        self.assertEqual(
            drift._validate_api_base("https://api.github.com/"),
            "https://api.github.com",
        )

    def test_parse_repo_valid_and_invalid_inputs(self) -> None:
        self.assertEqual(drift._parse_repo("owner/repo"), ("owner", "repo"))
        self.assertEqual(drift._parse_repo("  owner/repo  "), ("owner", "repo"))
        self.assertIs(apply_ruleset._parse_repo, drift._parse_repo)
        self.assertIs(apply_ruleset._validate_api_base, drift._validate_api_base)
        for bad_repo in ("", "   ", "only-owner", "/", "owner/", "/repo", "a/b/c"):
            with self.subTest(repo=bad_repo):
                with self.assertRaises(ValueError):
                    drift._parse_repo(bad_repo)

    def test_github_request_json_rejects_non_https_and_untrusted_host(self) -> None:
        for bad_url in (
            "http://api.github.com/repos/o/r/rulesets",
            "https://evil.example.com/repos/o/r/rulesets",
            "file:///etc/passwd",
        ):
            with self.subTest(url=bad_url):
                with self.assertRaises(ValueError):
                    drift._github_request_json("GET", bad_url, token="tok")
                with self.assertRaises(ValueError):
                    apply_ruleset._github_request_json("POST", bad_url, token="tok")

    def test_github_request_json_user_agent_header_selection(self) -> None:
        fake_resp = mock.MagicMock()
        fake_resp.status = 200
        fake_resp.read.return_value = b"{}"
        fake_resp.__enter__.return_value = fake_resp

        with mock.patch("urllib.request.urlopen", return_value=fake_resp) as mock_open:
            drift._github_get_json(
                "https://api.github.com/repos/o/r/rulesets", token="tok"
            )
            drift_req = mock_open.call_args.args[0]
            self.assertEqual(
                drift_req.get_header("User-agent"),
                "Project-HUGUR-Ruleset-Drift-Audit",
            )

        with mock.patch("urllib.request.urlopen", return_value=fake_resp) as mock_open:
            apply_ruleset._github_request_json(
                "POST",
                "https://api.github.com/repos/o/r/rulesets",
                token="tok",
                payload={"name": "test"},
            )
            apply_req = mock_open.call_args.args[0]
            self.assertEqual(
                apply_req.get_header("User-agent"),
                "Project-HUGUR-Ruleset-Apply",
            )

    def test_github_request_json_empty_body_handling(self) -> None:
        fake_204 = mock.MagicMock()
        fake_204.status = 204
        fake_204.read.return_value = b""
        fake_204.__enter__.return_value = fake_204

        with mock.patch("urllib.request.urlopen", return_value=fake_204):
            status, body = apply_ruleset._github_request_json(
                "DELETE",
                "https://api.github.com/repos/o/r/branches/master/protection",
                token="tok",
                allow_404=True,
            )
            self.assertEqual((status, body), (204, None))

        with mock.patch("urllib.request.urlopen", return_value=fake_204):
            with self.assertRaises(RuntimeError):
                drift._github_get_json(
                    "https://api.github.com/repos/o/r/rulesets", token="tok"
                )

    def test_negative_control_stale_required_status_check_context_fails(self) -> None:
        live = self._make_matching_live_ruleset()
        for rule in live["rules"]:
            if rule["type"] == "required_status_checks":
                rule["parameters"]["required_status_checks"].append(
                    {"context": "deleted-stale-job"}
                )

        drifts = drift.compare_ruleset_against_spec(live, self.spec)
        self.assertTrue(
            any("deleted-stale-job" in item for item in drifts),
            f"Expected stale context drift, got {drifts!r}",
        )

        result = drift.audit_rulesets([live], self.spec)
        self.assertFalse(result.passed)
        self.assertTrue(any("deleted-stale-job" in item for item in result.drifts))

        proc, summary = self._run_cli([live])
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("deleted-stale-job", proc.stdout)
        self.assertIn("**Status:** FAIL", summary)

    def test_negative_control_missing_non_hardcoded_spec_rule_fails(self) -> None:
        extended_spec = copy.deepcopy(self.spec)
        extended_spec["rules"].append({"type": "required_linear_history"})

        live_missing = self._make_matching_live_ruleset()
        drifts = drift.compare_ruleset_against_spec(live_missing, extended_spec)
        self.assertIn("missing required rule: 'required_linear_history'", drifts)

        result = drift.audit_rulesets([live_missing], extended_spec)
        self.assertFalse(result.passed)
        self.assertIn("missing required rule: 'required_linear_history'", result.drifts)

        # Positive control: passes once the new spec rule is present on live.
        live_present = copy.deepcopy(live_missing)
        live_present["rules"].append({"type": "required_linear_history"})
        self.assertEqual(
            drift.compare_ruleset_against_spec(live_present, extended_spec), []
        )
        self.assertTrue(drift.audit_rulesets([live_present], extended_spec).passed)

    def test_fetch_live_rulesets_follows_link_pagination(self) -> None:
        requested_urls: list[str] = []

        def fake_urlopen(
            req: urllib.request.Request, timeout: int = 20
        ) -> mock.MagicMock:
            url = req.full_url
            requested_urls.append(url)
            resp = mock.MagicMock()
            resp.__enter__.return_value = resp
            if (
                "rulesets?includes_parents=false&per_page=100" in url
                and "page=2" not in url
            ):
                resp.read.return_value = json.dumps(
                    [
                        {"id": 101, "target": "branch", "name": "ruleset-page-1"},
                        {"id": 102, "target": "tag", "name": "tag-ruleset-ignored"},
                    ]
                ).encode("utf-8")
                resp.headers = {
                    "Link": (
                        '<https://api.github.com/repos/o/r/rulesets?includes_parents=false&per_page=100&page=2>; rel="next", '
                        '<https://api.github.com/repos/o/r/rulesets?includes_parents=false&per_page=100&page=2>; rel="last"'
                    )
                }
            elif "page=2" in url:
                resp.read.return_value = json.dumps(
                    [{"id": 202, "target": "branch", "name": "ruleset-page-2"}]
                ).encode("utf-8")
                resp.headers = {
                    "Link": '<https://api.github.com/repos/o/r/rulesets?includes_parents=false&per_page=100&page=1>; rel="prev"'
                }
            elif url.endswith("/rulesets/101"):
                resp.read.return_value = json.dumps(
                    {"id": 101, "target": "branch", "name": "ruleset-page-1"}
                ).encode("utf-8")
                resp.headers = {}
            elif url.endswith("/rulesets/202"):
                resp.read.return_value = json.dumps(
                    {"id": 202, "target": "branch", "name": "ruleset-page-2"}
                ).encode("utf-8")
                resp.headers = {}
            else:
                raise AssertionError(f"Unexpected URL requested: {url}")
            return resp

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            rulesets = drift.fetch_live_rulesets("o/r", token="tok")

        self.assertEqual([r["id"] for r in rulesets], [101, 202])
        self.assertTrue(
            requested_urls[0].endswith("/rulesets?includes_parents=false&per_page=100")
        )
        self.assertIn(
            "https://api.github.com/repos/o/r/rulesets?includes_parents=false&per_page=100&page=2",
            requested_urls,
        )

    def test_fetch_live_rulesets_rejects_untrusted_pagination_link(self) -> None:
        for bad_next in (
            "https://evil.example.com/repos/o/r/rulesets?page=2",
            "http://api.github.com/repos/o/r/rulesets?page=2",
            "https://user:pass@api.github.com/repos/o/r/rulesets?page=2",
        ):
            with self.subTest(bad_next=bad_next):
                requested_urls: list[str] = []

                def fake_urlopen(
                    req: urllib.request.Request,
                    timeout: int = 20,
                    next_url: str = bad_next,
                    _urls: list[str] = requested_urls,
                ) -> mock.MagicMock:
                    _urls.append(req.full_url)
                    resp = mock.MagicMock()
                    resp.__enter__.return_value = resp
                    resp.read.return_value = b"[]"
                    resp.headers = {"Link": f'<{next_url}>; rel="next"'}
                    return resp

                with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
                    with self.assertRaises(ValueError):
                        drift.fetch_live_rulesets("o/r", token="tok")
                self.assertEqual(len(requested_urls), 1)

    def test_extract_spec_legacy_branches_ignores_symbolic_and_globs(self) -> None:
        self.assertEqual(
            drift.extract_spec_legacy_branches(self.spec),
            ["master", "build-stage"],
        )
        custom_spec = {
            "conditions": {
                "ref_name": {
                    "include": [
                        "~DEFAULT_BRANCH",
                        "~ALL",
                        "refs/heads/release/*",
                        "refs/heads/hotfix-?",
                        "refs/heads/v[0-9]",
                        "refs/heads/master",
                        "refs/heads/build-stage",
                        "refs/heads/master",
                    ]
                }
            }
        }
        self.assertEqual(
            drift.extract_spec_legacy_branches(custom_spec),
            ["master", "build-stage"],
        )
        self.assertEqual(
            drift.extract_spec_legacy_branches(
                {"conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"]}}}
            ),
            ["master"],
        )

    def test_negative_control_active_legacy_protection_on_build_stage_while_master_clean_fails(
        self,
    ) -> None:
        live = self._make_matching_live_ruleset()
        result = drift.audit_rulesets(
            [live],
            self.spec,
            legacy_branch_protections={
                "master": None,
                "build-stage": {"enforce_admins": {"enabled": False}},
            },
        )
        self.assertFalse(result.passed)
        self.assertTrue(
            any("branches/build-stage/protection" in d for d in result.drifts),
            f"Expected build-stage legacy protection drift, got {result.drifts!r}",
        )
        self.assertFalse(
            any("branches/master/protection" in d for d in result.drifts),
            f"Did not expect master legacy protection drift, got {result.drifts!r}",
        )

        # Verify main() defaults to auditing both master and build-stage from spec.
        queried_branches: list[str] = []

        def fake_legacy(
            repo: str,
            token: str,
            branch: str = "master",
            api_base: str = drift.DEFAULT_API_BASE,
            timeout: int = 20,
        ) -> dict | None:
            queried_branches.append(branch)
            if branch == "build-stage":
                return {"enforce_admins": {"enabled": False}}
            return None

        with (
            mock.patch.dict(os.environ, {"RULESET_AUDIT_TOKEN": "tok"}, clear=False),
            mock.patch.object(drift, "fetch_live_rulesets", return_value=[live]),
            mock.patch.object(
                drift, "fetch_legacy_branch_protection", side_effect=fake_legacy
            ),
            mock.patch("sys.stdout", new_callable=io.StringIO) as fake_out,
            mock.patch("sys.stderr", new_callable=io.StringIO) as fake_err,
        ):
            rc = drift.main(
                ["--spec", str(SPEC_PATH), "--repo", "hirushasuhan/Project-HUGUR"]
            )

        self.assertEqual(queried_branches, ["master", "build-stage"])
        self.assertEqual(rc, 1)
        self.assertIn("branches/build-stage/protection", fake_out.getvalue())
        self.assertIn("branches/build-stage/protection", fake_err.getvalue())

        # Positive control: passes when both master and build-stage have no legacy protection.
        queried_branches.clear()
        with (
            mock.patch.dict(os.environ, {"RULESET_AUDIT_TOKEN": "tok"}, clear=False),
            mock.patch.object(drift, "fetch_live_rulesets", return_value=[live]),
            mock.patch.object(
                drift,
                "fetch_legacy_branch_protection",
                side_effect=lambda *a, **kw: (
                    queried_branches.append(kw["branch"]) or None
                ),
            ),
            mock.patch("sys.stdout", new_callable=io.StringIO),
        ):
            rc_clean = drift.main(
                ["--spec", str(SPEC_PATH), "--repo", "hirushasuhan/Project-HUGUR"]
            )

        self.assertEqual(queried_branches, ["master", "build-stage"])
        self.assertEqual(rc_clean, 0)

    def test_ruleset_drift_audit_workflow_has_concurrency_and_multi_branch_audit(
        self,
    ) -> None:
        workflow_path = REPO_ROOT / ".github" / "workflows" / "ruleset-drift-audit.yml"
        content = workflow_path.read_text(encoding="utf-8")
        self.assertIn("concurrency:", content)
        self.assertIn(
            "group: ${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}",
            content,
        )
        self.assertIn("cancel-in-progress: true", content)
        self.assertIn("--legacy-branch master", content)
        self.assertIn("--legacy-branch build-stage", content)

    def test_ruleset_drift_audit_workflow_mints_github_app_token_with_sha_pin(
        self,
    ) -> None:
        workflow_path = REPO_ROOT / ".github" / "workflows" / "ruleset-drift-audit.yml"
        content = workflow_path.read_text(encoding="utf-8")
        self.assertIn("permissions:\n  contents: read", content)
        self.assertRegex(
            content,
            r"uses:\s+actions/create-github-app-token@[0-9a-f]{40}\b",
        )
        self.assertIn("id: ruleset_audit_app_token", content)
        self.assertIn(
            "if: github.event_name != 'pull_request' && vars.RULESET_AUDIT_APP_ID != ''",
            content,
        )
        self.assertIn("app-id: ${{ vars.RULESET_AUDIT_APP_ID }}", content)
        self.assertIn(
            "private-key: ${{ secrets.RULESET_AUDIT_APP_PRIVATE_KEY }}", content
        )
        self.assertIn("permission-administration: read", content)
        self.assertIn(
            "RULESET_AUDIT_TOKEN: ${{ steps.ruleset_audit_app_token.outputs.token }}",
            content,
        )
        self.assertNotIn("secrets.RULESET_AUDIT_TOKEN", content)
        self.assertIn("--allow-omitted-bypass-actors", content)

    def test_negative_control_missing_token_diagnostic_mentions_github_app_config(
        self,
    ) -> None:
        proc, _ = self._run_cli(
            None,
            extra_args=["--repo", "hirushasuhan/Project-HUGUR"],
            env_overrides={"RULESET_AUDIT_TOKEN": "   "},
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("title=ruleset-drift-audit missing token", proc.stderr)
        self.assertIn("RULESET_AUDIT_TOKEN", proc.stderr)
        self.assertIn("vars.RULESET_AUDIT_APP_ID", proc.stderr)
        self.assertIn("secrets.RULESET_AUDIT_APP_PRIVATE_KEY", proc.stderr)
        self.assertIn("Administration: Read-only", proc.stderr)

    def test_negative_control_http_401_diagnostic_distinguishes_auth_failure(
        self,
    ) -> None:
        err_401 = urllib.error.HTTPError(
            url="https://api.github.com/repos/hirushasuhan/Project-HUGUR/rulesets",
            code=401,
            msg="Unauthorized",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(b'{"message": "Bad credentials"}'),
        )
        with (
            mock.patch.dict(os.environ, {"RULESET_AUDIT_TOKEN": "tok"}, clear=False),
            mock.patch("urllib.request.urlopen", side_effect=err_401),
            mock.patch("sys.stderr", new_callable=io.StringIO) as fake_err,
        ):
            rc = drift.main(
                ["--spec", str(SPEC_PATH), "--repo", "hirushasuhan/Project-HUGUR"]
            )
        self.assertEqual(rc, 1)
        err = fake_err.getvalue()
        self.assertIn("title=ruleset-drift-audit auth error (HTTP 401)", err)
        self.assertIn("HTTP 401", err)
        self.assertIn("vars.RULESET_AUDIT_APP_ID", err)
        self.assertIn("secrets.RULESET_AUDIT_APP_PRIVATE_KEY", err)

    def test_negative_control_http_403_diagnostic_distinguishes_permission_failure(
        self,
    ) -> None:
        err_403 = urllib.error.HTTPError(
            url="https://api.github.com/repos/hirushasuhan/Project-HUGUR/rulesets",
            code=403,
            msg="Forbidden",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(b'{"message": "Resource not accessible by integration"}'),
        )
        with (
            mock.patch.dict(os.environ, {"RULESET_AUDIT_TOKEN": "tok"}, clear=False),
            mock.patch("urllib.request.urlopen", side_effect=err_403),
            mock.patch("sys.stderr", new_callable=io.StringIO) as fake_err,
        ):
            rc = drift.main(
                ["--spec", str(SPEC_PATH), "--repo", "hirushasuhan/Project-HUGUR"]
            )
        self.assertEqual(rc, 1)
        err = fake_err.getvalue()
        self.assertIn("title=ruleset-drift-audit permission error (HTTP 403)", err)
        self.assertIn("HTTP 403", err)
        self.assertIn("Administration: Read-only", err)

    def test_negative_control_http_500_diagnostic_reports_generic_api_error(
        self,
    ) -> None:
        err_500 = urllib.error.HTTPError(
            url="https://api.github.com/repos/hirushasuhan/Project-HUGUR/rulesets",
            code=500,
            msg="Internal Server Error",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(b'{"message": "Server Error"}'),
        )
        with (
            mock.patch.dict(os.environ, {"RULESET_AUDIT_TOKEN": "tok"}, clear=False),
            mock.patch("urllib.request.urlopen", side_effect=err_500),
            mock.patch("sys.stderr", new_callable=io.StringIO) as fake_err,
        ):
            rc = drift.main(
                ["--spec", str(SPEC_PATH), "--repo", "hirushasuhan/Project-HUGUR"]
            )
        self.assertEqual(rc, 1)
        err = fake_err.getvalue()
        self.assertIn("title=ruleset-drift-audit API error", err)
        self.assertIn("HTTP 500", err)
        self.assertNotIn("HTTP 401", err)
        self.assertNotIn("HTTP 403", err)

    def test_negative_control_omitted_bypass_actors_payload_explains_permission_gap(
        self,
    ) -> None:
        for case_label, mutator in (
            ("omitted_key", lambda live: live.pop("bypass_actors", None)),
            ("null_value", lambda live: live.__setitem__("bypass_actors", None)),
        ):
            with self.subTest(case=case_label):
                live = self._make_matching_live_ruleset()
                mutator(live)
                proc, summary = self._run_cli([live])
                self.assertEqual(proc.returncode, 1)
                self.assertIn(
                    "bypass_actors omitted from live ruleset payload", proc.stdout
                )
                self.assertIn("Administration: Read-only", proc.stdout)
                self.assertIn("Administration: Read-only", proc.stderr)
                self.assertIn("**Status:** FAIL", summary)

        with self.subTest(case="non_list_payload"):
            live = self._make_matching_live_ruleset()
            live["bypass_actors"] = {"unexpected": True}
            proc, _ = self._run_cli([live])
            self.assertEqual(proc.returncode, 1)
            self.assertIn("bypass_actors non-list payload", proc.stdout)
            self.assertIn("dict", proc.stdout)

    def test_allow_omitted_bypass_actors_warns_for_readonly_and_still_gates_other_drifts(
        self,
    ) -> None:
        # Positive control: omitted or null bypass_actors passes with explicit warning.
        for case_label, mutator in (
            ("omitted_key", lambda live: live.pop("bypass_actors", None)),
            ("null_value", lambda live: live.__setitem__("bypass_actors", None)),
        ):
            with self.subTest(case=case_label):
                live = self._make_matching_live_ruleset()
                mutator(live)
                proc, summary = self._run_cli(
                    [live], extra_args=["--allow-omitted-bypass-actors"]
                )
                self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
                self.assertIn("**Status:** PASS", summary)
                self.assertIn("### Warnings", summary)
                self.assertIn(
                    "bypass_actors omitted from live ruleset payload", summary
                )
                self.assertIn(
                    "::warning title=ruleset-drift-audit warning::", proc.stderr
                )

        # Negative control 1: present but mismatched bypass_actors still fails.
        with self.subTest(case="mismatched_bypass_still_fails"):
            live = self._make_matching_live_ruleset()
            live["bypass_actors"] = []
            proc, summary = self._run_cli(
                [live], extra_args=["--allow-omitted-bypass-actors"]
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("bypass_actors mismatch", proc.stdout)
            self.assertIn("**Status:** FAIL", summary)

        # Negative control 2: present non-list bypass_actors still fails.
        with self.subTest(case="non_list_bypass_still_fails"):
            live = self._make_matching_live_ruleset()
            live["bypass_actors"] = {"unexpected": True}
            proc, _ = self._run_cli(
                [live], extra_args=["--allow-omitted-bypass-actors"]
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("bypass_actors non-list payload", proc.stdout)

        # Negative control 3: omitted bypass_actors with enforcement drift still fails.
        with self.subTest(case="other_rule_drift_still_fails"):
            live = self._make_matching_live_ruleset()
            live.pop("bypass_actors", None)
            live["enforcement"] = "disabled"
            proc, summary = self._run_cli(
                [live], extra_args=["--allow-omitted-bypass-actors"]
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("enforcement mismatch", proc.stdout)
            self.assertIn("### Warnings", summary)


class TestApplyRuleset(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))

    def _make_matching_live_ruleset(self, ruleset_id: int = 99) -> dict:
        live = copy.deepcopy(self.spec)
        live["id"] = ruleset_id
        return live

    def test_dry_run_default_never_issues_write_requests(self) -> None:
        queried_branches: list[str] = []

        def fake_legacy(
            repo: str,
            token: str,
            branch: str = "master",
            api_base: str = drift.DEFAULT_API_BASE,
            timeout: int = 20,
        ) -> dict | None:
            queried_branches.append(branch)
            return {"enforce_admins": {"enabled": False}}

        with (
            mock.patch.object(drift, "fetch_live_rulesets", return_value=[]),
            mock.patch.object(
                drift,
                "fetch_legacy_branch_protection",
                side_effect=fake_legacy,
            ),
            mock.patch.object(apply_ruleset, "_github_request_json") as mock_write,
        ):
            plan = apply_ruleset.apply_ruleset(
                repo="hirushasuhan/Project-HUGUR",
                spec=self.spec,
                token="test-token",
                apply=False,
                remove_legacy_protection=True,
            )

        self.assertEqual(plan.ruleset_action, "create")
        self.assertEqual(plan.legacy_action, "delete")
        self.assertTrue(plan.legacy_protection_present)
        self.assertEqual(
            plan.legacy_branch_actions,
            {"master": "delete", "build-stage": "delete"},
        )
        self.assertEqual(queried_branches, ["master", "build-stage"])
        self.assertIsNone(plan.post_apply_audit)
        self.assertFalse(plan.applied)
        mock_write.assert_not_called()

    def test_apply_creates_ruleset_and_deletes_legacy_protection(self) -> None:
        created = self._make_matching_live_ruleset(99)
        legacy_responses: list[dict | None] = [
            {"enforce_admins": {"enabled": False}},  # pre-apply master
            None,  # pre-apply build-stage
            None,  # post-apply master
            None,  # post-apply build-stage
        ]
        with (
            mock.patch.object(
                drift, "fetch_live_rulesets", side_effect=[[], [created]]
            ),
            mock.patch.object(
                drift,
                "fetch_legacy_branch_protection",
                side_effect=legacy_responses,
            ),
            mock.patch.object(
                apply_ruleset, "_github_request_json", return_value=(201, {"id": 99})
            ) as mock_write,
        ):
            plan = apply_ruleset.apply_ruleset(
                repo="hirushasuhan/Project-HUGUR",
                spec=self.spec,
                token="test-token",
                apply=True,
                remove_legacy_protection=True,
            )

        self.assertEqual(plan.ruleset_action, "create")
        self.assertEqual(plan.legacy_action, "delete")
        self.assertEqual(
            plan.legacy_branch_actions,
            {"master": "delete", "build-stage": "absent"},
        )
        self.assertTrue(plan.applied)
        self.assertIsNotNone(plan.post_apply_audit)
        assert plan.post_apply_audit is not None
        self.assertTrue(plan.post_apply_audit.passed)
        self.assertEqual(plan.post_apply_audit.drifts, ())
        self.assertEqual(mock_write.call_count, 2)
        first_call = mock_write.call_args_list[0]
        self.assertEqual(first_call.args[0], "POST")
        self.assertTrue(first_call.args[1].endswith("/rulesets"))
        second_call = mock_write.call_args_list[1]
        self.assertEqual(second_call.args[0], "DELETE")
        self.assertTrue(second_call.args[1].endswith("/branches/master/protection"))

    def test_apply_multi_branch_legacy_cleanup_defaults_to_all_spec_branches(
        self,
    ) -> None:
        created = self._make_matching_live_ruleset(101)
        queried_branches: list[str] = []
        pre_state: dict[str, dict | None] = {
            "master": {"enforce_admins": {"enabled": False}},
            "build-stage": {"enforce_admins": {"enabled": False}},
        }
        post_state: dict[str, dict | None] = {
            "master": None,
            "build-stage": None,
        }
        call_index = 0

        def fake_legacy(
            repo: str,
            token: str,
            branch: str = "master",
            api_base: str = drift.DEFAULT_API_BASE,
            timeout: int = 20,
        ) -> dict | None:
            nonlocal call_index
            queried_branches.append(branch)
            call_index += 1
            return pre_state[branch] if call_index <= 2 else post_state[branch]

        with (
            mock.patch.object(
                drift, "fetch_live_rulesets", side_effect=[[], [created]]
            ),
            mock.patch.object(
                drift, "fetch_legacy_branch_protection", side_effect=fake_legacy
            ),
            mock.patch.object(
                apply_ruleset, "_github_request_json", return_value=(201, {"id": 101})
            ) as mock_write,
        ):
            plan = apply_ruleset.apply_ruleset(
                repo="hirushasuhan/Project-HUGUR",
                spec=self.spec,
                token="test-token",
                apply=True,
                remove_legacy_protection=True,
            )

        self.assertEqual(
            queried_branches, ["master", "build-stage", "master", "build-stage"]
        )
        self.assertEqual(
            plan.legacy_branch_actions,
            {"master": "delete", "build-stage": "delete"},
        )
        self.assertEqual(mock_write.call_count, 3)
        self.assertEqual(mock_write.call_args_list[0].args[0], "POST")
        self.assertEqual(mock_write.call_args_list[1].args[0], "DELETE")
        self.assertTrue(
            mock_write.call_args_list[1].args[1].endswith("/branches/master/protection")
        )
        self.assertEqual(mock_write.call_args_list[2].args[0], "DELETE")
        self.assertTrue(
            mock_write.call_args_list[2]
            .args[1]
            .endswith("/branches/build-stage/protection")
        )
        self.assertIsNotNone(plan.post_apply_audit)
        assert plan.post_apply_audit is not None
        self.assertTrue(plan.post_apply_audit.passed)

    def test_apply_cli_repeatable_legacy_branch_flags(self) -> None:
        matching = self._make_matching_live_ruleset(303)
        queried_branches: list[str] = []

        def fake_legacy(
            repo: str,
            token: str,
            branch: str = "master",
            api_base: str = drift.DEFAULT_API_BASE,
            timeout: int = 20,
        ) -> dict | None:
            queried_branches.append(branch)
            return None

        with (
            mock.patch.dict(os.environ, {"GITHUB_TOKEN": "tok"}, clear=False),
            mock.patch.object(drift, "fetch_live_rulesets", return_value=[matching]),
            mock.patch.object(
                drift, "fetch_legacy_branch_protection", side_effect=fake_legacy
            ),
            mock.patch("sys.stdout", new_callable=io.StringIO) as fake_out,
        ):
            rc = apply_ruleset.main(
                [
                    "--spec",
                    str(SPEC_PATH),
                    "--repo",
                    "hirushasuhan/Project-HUGUR",
                    "--remove-legacy-protection",
                    "--legacy-branch",
                    "master",
                    "--legacy-branch",
                    "release-1",
                ]
            )

        self.assertEqual(rc, 0)
        self.assertEqual(queried_branches, ["master", "release-1"])
        out = fake_out.getvalue()
        self.assertIn("Legacy protection (master): NO-OP", out)
        self.assertIn("Legacy protection (release-1): NO-OP", out)

    def test_apply_updates_drifted_ruleset_and_skips_absent_legacy(self) -> None:
        drifted = copy.deepcopy(self.spec)
        drifted["id"] = 777
        for rule in drifted["rules"]:
            if rule["type"] == "pull_request":
                rule["parameters"]["required_review_thread_resolution"] = False
        fixed = self._make_matching_live_ruleset(777)

        with (
            mock.patch.object(
                drift, "fetch_live_rulesets", side_effect=[[drifted], [fixed]]
            ),
            mock.patch.object(
                drift, "fetch_legacy_branch_protection", return_value=None
            ),
            mock.patch.object(
                apply_ruleset, "_github_request_json", return_value=(200, {"id": 777})
            ) as mock_write,
        ):
            plan = apply_ruleset.apply_ruleset(
                repo="hirushasuhan/Project-HUGUR",
                spec=self.spec,
                token="test-token",
                apply=True,
                remove_legacy_protection=True,
            )

        self.assertEqual(plan.ruleset_action, "update")
        self.assertEqual(plan.existing_ruleset_id, 777)
        self.assertEqual(plan.legacy_action, "absent")
        self.assertEqual(
            plan.legacy_branch_actions,
            {"master": "absent", "build-stage": "absent"},
        )
        self.assertIsNotNone(plan.post_apply_audit)
        assert plan.post_apply_audit is not None
        self.assertTrue(plan.post_apply_audit.passed)
        self.assertEqual(mock_write.call_count, 1)
        self.assertEqual(mock_write.call_args.args[0], "PUT")
        self.assertTrue(mock_write.call_args.args[1].endswith("/rulesets/777"))

    def test_apply_is_idempotent_noop_when_ruleset_matches(self) -> None:
        matching = copy.deepcopy(self.spec)
        matching["id"] = 888
        with (
            mock.patch.object(drift, "fetch_live_rulesets", return_value=[matching]),
            mock.patch.object(apply_ruleset, "_github_request_json") as mock_write,
        ):
            plan = apply_ruleset.apply_ruleset(
                repo="hirushasuhan/Project-HUGUR",
                spec=self.spec,
                token="test-token",
                apply=True,
                remove_legacy_protection=False,
            )

        self.assertEqual(plan.ruleset_action, "noop")
        self.assertEqual(plan.drifts, ())
        self.assertIsNotNone(plan.post_apply_audit)
        assert plan.post_apply_audit is not None
        self.assertTrue(plan.post_apply_audit.passed)
        mock_write.assert_not_called()

    def test_negative_control_post_apply_verification_failure_exits_nonzero(
        self,
    ) -> None:
        # Simulate live API still returning residual legacy protection on build-stage
        # after --apply --remove-legacy-protection.
        matching = self._make_matching_live_ruleset(404)
        legacy_sequence: list[dict | None] = [
            {"enforce_admins": {"enabled": False}},  # pre-apply master
            {"enforce_admins": {"enabled": False}},  # pre-apply build-stage
            None,  # post-apply master
            {"enforce_admins": {"enabled": False}},  # post-apply build-stage still set!
        ]

        with (
            mock.patch.dict(os.environ, {"GITHUB_TOKEN": "tok"}, clear=False),
            mock.patch.object(
                drift, "fetch_live_rulesets", side_effect=[[], [matching]]
            ),
            mock.patch.object(
                drift,
                "fetch_legacy_branch_protection",
                side_effect=legacy_sequence,
            ),
            mock.patch.object(
                apply_ruleset, "_github_request_json", return_value=(201, {"id": 404})
            ),
            mock.patch("sys.stdout", new_callable=io.StringIO) as fake_out,
            mock.patch("sys.stderr", new_callable=io.StringIO) as fake_err,
        ):
            rc = apply_ruleset.main(
                [
                    "--spec",
                    str(SPEC_PATH),
                    "--repo",
                    "hirushasuhan/Project-HUGUR",
                    "--apply",
                    "--remove-legacy-protection",
                ]
            )

        self.assertEqual(rc, 1)
        self.assertIn("Post-apply verification: FAIL", fake_out.getvalue())
        self.assertIn("branches/build-stage/protection", fake_out.getvalue())
        self.assertIn("Post-apply ruleset verification failed", fake_err.getvalue())

    def test_negative_control_post_apply_ruleset_drift_exits_nonzero(self) -> None:
        drifted = self._make_matching_live_ruleset(505)
        drifted["enforcement"] = "evaluate"

        with (
            mock.patch.dict(os.environ, {"GITHUB_TOKEN": "tok"}, clear=False),
            mock.patch.object(
                drift, "fetch_live_rulesets", side_effect=[[], [drifted]]
            ),
            mock.patch.object(
                apply_ruleset, "_github_request_json", return_value=(201, {"id": 505})
            ),
            mock.patch("sys.stdout", new_callable=io.StringIO) as fake_out,
            mock.patch("sys.stderr", new_callable=io.StringIO) as fake_err,
        ):
            rc = apply_ruleset.main(
                [
                    "--spec",
                    str(SPEC_PATH),
                    "--repo",
                    "hirushasuhan/Project-HUGUR",
                    "--apply",
                ]
            )

        self.assertEqual(rc, 1)
        self.assertIn("Post-apply verification: FAIL", fake_out.getvalue())
        self.assertIn("enforcement mismatch", fake_err.getvalue())

    def test_apply_validates_api_base_and_missing_token_fails_closed(self) -> None:
        with self.assertRaises(ValueError):
            apply_ruleset._validate_api_base("http://api.github.com")
        with self.assertRaises(ValueError):
            apply_ruleset._validate_api_base("https://evil.example.com")
        self.assertEqual(
            apply_ruleset._validate_api_base("https://api.github.com/"),
            "https://api.github.com",
        )

        env = dict(os.environ)
        env.pop("GITHUB_TOKEN", None)
        proc = subprocess.run(
            [
                sys.executable,
                str(APPLY_SCRIPT_PATH),
                "--repo",
                "hirushasuhan/Project-HUGUR",
                "--spec",
                str(SPEC_PATH),
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("GITHUB_TOKEN", proc.stderr)


if __name__ == "__main__":
    unittest.main()
