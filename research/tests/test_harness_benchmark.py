"""Benchmark quality, availability and matched-arm negative controls."""

import json
import unittest
from unittest.mock import MagicMock, patch

try:
    import _bootstrap  # noqa: F401
except ImportError:
    from . import _bootstrap  # noqa: F401

from research import harness_benchmark


class HarnessBenchmarkTests(unittest.TestCase):
    def test_matched_arms_and_no_model_probe_misreported_as_quality(self):
        calls = []

        def query(system, prompt, seed):
            calls.append((system, prompt, seed))
            task = next(
                (t for t in harness_benchmark.TASKS if t["prompt"] == prompt), None
            )
            if task is None:
                return '{"answer":"ready","sources":[]}'
            return json.dumps({"answer": task["answer"], "sources": task["sources"]})

        report = harness_benchmark.run_benchmark("fixture", query_fn=query)
        self.assertEqual(report["status"], "completed")
        self.assertEqual(report["baseline"]["total_runs"], 16)
        self.assertEqual(report["candidate"]["pass_rate"], 1)
        self.assertEqual(len(calls), 33)
        self.assertTrue(report["quality_evaluated"])

    def test_unavailable_model_returns_blocked_without_quality_scores(self):
        def unavailable(*_):
            raise ConnectionError("unavailable")

        report = harness_benchmark.run_benchmark("missing", query_fn=unavailable)
        self.assertEqual(report["status"], "blocked")
        self.assertFalse(report["quality_evaluated"])
        self.assertNotIn("baseline", report)

    def test_grader_rejects_hallucinated_sources_and_invalid_payloads(self):
        task = harness_benchmark.TASKS[3]
        self.assertFalse(
            harness_benchmark.grade_reply(
                task, '{"answer":"12","sources":["invented"]}'
            )
        )
        self.assertFalse(
            harness_benchmark.grade_reply(task, '{"answer":"12","sources":[1,"A"]}')
        )
        self.assertFalse(harness_benchmark.grade_reply(task, "not JSON"))

    def test_local_endpoint_guard_rejects_remote_and_bridge_port(self):
        for endpoint in (
            "https://example.com",
            "http://127.0.0.1:80",
            "http://name:password@127.0.0.1:11434",
        ):
            with self.assertRaises(ValueError):
                harness_benchmark._query_local(
                    endpoint, "fixture", "system", "prompt", 42, 1
                )

    def test_allowed_loopback_request_sets_matching_json_and_seed_controls(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = (
            b'{"choices":[{"message":{"content":"ok"}}]}'
        )
        with patch.object(
            harness_benchmark.net_guard, "guarded_urlopen", return_value=response
        ) as send:
            reply = harness_benchmark._query_local(
                "http://127.0.0.1:11434", "fixture", "system", "prompt", 42, 1
            )
        self.assertEqual(reply, "ok")
        payload = json.loads(send.call_args.args[0].data)
        self.assertEqual(payload["seed"], 42)
        self.assertEqual(payload["response_format"]["type"], "json_schema")
        self.assertEqual(
            payload["response_format"]["json_schema"]["schema"]["properties"][
                "sources"
            ]["maxItems"],
            0,
        )

    def test_conflict_can_cite_supplied_sources_without_inventing_evidence(self):
        task = next(t for t in harness_benchmark.TASKS if t["id"] == "contradiction")
        self.assertTrue(
            harness_benchmark.grade_reply(
                task, '{"answer":"unknown","sources":["A","B"]}'
            )
        )

    def test_source_schema_contains_only_supplied_identifiers(self):
        schema = harness_benchmark.response_format_for_prompt(
            "Source [A] gives evidence. Source [B] contradicts it."
        )
        self.assertEqual(
            schema["json_schema"]["schema"]["properties"]["sources"]["items"]["enum"],
            ["A", "B"],
        )
