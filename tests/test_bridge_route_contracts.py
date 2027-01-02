"""UI-to-bridge HTTP API contract tests and uncalled-route disposition audit.

Extracts every ``/api/`` call site from ``desktop/ui/app.js`` and
``desktop/ui/mcp_app_host.js``, verifies that 100% of UI call sites resolve to a
registered route in ``desktop.bridge_server.BRIDGE_API_ROUTE_REGISTRY``, includes
negative controls proving unmatched UI routes fail, and audits exact bridge
routes with no caller in those two UI entrypoints against an explicit
disposition table.
"""

from __future__ import annotations

import http.client
import json
import re
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent

from desktop import bridge_server  # noqa: E402
from desktop.bridge.contracts import (  # noqa: E402
    ContractValidationError,
    export_contract_manifest,
    export_sse_fixtures,
    validate_sse_event,
)
from desktop.bridge.events import BridgeEventBus  # noqa: E402
from desktop.bridge.routes import BRIDGE_ROUTER  # noqa: E402

UI_CONTRACT_FILES: tuple[Path, ...] = (
    *sorted((REPO_ROOT / "desktop" / "ui" / "modules").rglob("*.js")),
    REPO_ROOT / "desktop" / "ui" / "mcp_app_host.js",
)

# Explicit disposition list for exact bridge routes that have no direct caller
# in desktop/ui/app.js or desktop/ui/mcp_app_host.js. Any newly added uncalled
# route must be explicitly classified here or wired to the UI.
UNCALLED_EXACT_ROUTE_DISPOSITIONS: dict[tuple[str, str], str] = {
    ("POST", "/api/plugins/runtime"): "explicit_verified_plugin_runtime_api",
    ("DELETE", "/api/rag/collections"): "rest_alias_for_post_delete_collection",
    ("GET", "/api/context/budget"): "review_candidate_diagnostics_api",
    ("GET", "/api/cowork/runbooks"): "review_candidate_cowork_api",
    ("GET", "/api/desktop/dev_servers"): "review_candidate_desktop_api",
    ("GET", "/api/diagnostics/export"): "review_candidate_diagnostics_api",
    ("GET", "/api/finetune/telemetry"): "review_candidate_finetune_api",
    ("GET", "/api/github/ci"): "review_candidate_github_api",
    ("GET", "/api/github/prs"): "review_candidate_github_api",
    ("GET", "/api/github/status"): "review_candidate_github_api",
    ("GET", "/api/graph/overview"): "review_candidate_graphify_api",
    ("GET", "/api/health"): "external_runtime_caller_tauri_and_launcher",
    ("GET", "/api/installed-models"): "legacy_alias_for_api_models",
    ("GET", "/api/mcp/resources"): "review_candidate_mcp_api",
    ("GET", "/api/mcp_apps/list"): "review_candidate_mcp_apps_api",
    ("GET", "/api/models"): "review_candidate_models_api",
    ("GET", "/api/models/gguf_roots"): "review_candidate_models_api",
    ("GET", "/api/models/hf_files"): "review_candidate_models_api",
    ("GET", "/api/models/search"): "review_candidate_models_api",
    ("GET", "/api/plugins/list"): "review_candidate_plugins_api",
    ("GET", "/api/rag/status"): "review_candidate_rag_api",
    ("GET", "/api/search"): "review_candidate_search_api",
    ("GET", "/api/sessions"): "review_candidate_sessions_api",
    ("GET", "/api/skills/learned"): "review_candidate_skills_api",
    ("GET", "/api/system/diagnostics"): "review_candidate_diagnostics_api",
    ("GET", "/api/system/hardware"): "legacy_alias_for_api_doctor",
    ("GET", "/api/traces/detail"): "review_candidate_traces_api",
    ("GET", "/api/utils/select_folder"): "legacy_get_alias_for_post_select_folder",
    ("GET", "/api/weather"): "review_candidate_weather_api",
    ("POST", "/api/cowork/council"): "review_candidate_cowork_api",
    ("POST", "/api/cowork/tasks/progress"): "review_candidate_cowork_api",
    ("POST", "/api/desktop/state"): "review_candidate_desktop_api",
    ("POST", "/api/desktop/verify_webapp"): "review_candidate_desktop_api",
    ("POST", "/api/eval/replay_compare"): "review_candidate_eval_api",
    ("POST", "/api/factcheck"): "review_candidate_factcheck_api",
    ("POST", "/api/finetune/dataset"): "review_candidate_finetune_api",
    ("POST", "/api/graph/affected"): "review_candidate_graphify_api",
    ("POST", "/api/graph/query"): "review_candidate_graphify_api",
    ("POST", "/api/graph/reflect"): "review_candidate_graphify_api",
    ("POST", "/api/image/generate"): "review_candidate_image_api",
    ("POST", "/api/mcp/delete"): "review_candidate_mcp_api",
    ("POST", "/api/mcp/elicitation_check"): "review_candidate_mcp_api",
    ("POST", "/api/mcp/import"): "review_candidate_mcp_api",
    ("POST", "/api/mcp/resource_read"): "review_candidate_mcp_api",
    ("POST", "/api/models/recommended/refresh"): "review_candidate_models_api",
    ("POST", "/api/openui/tool_call"): "external_runtime_caller_openui_host_js",
    ("POST", "/api/projects/validate_path"): "review_candidate_projects_api",
    ("POST", "/api/skills/learn_from_chat"): "review_candidate_skills_api",
    ("POST", "/api/team/debug"): "review_candidate_team_api",
    ("POST", "/api/team/explore"): "review_candidate_team_api",
    ("POST", "/api/team/plan"): "review_candidate_team_api",
    ("POST", "/api/update/check"): "post_alias_for_get_update_check",
}

_STRING_LITERAL_API_RE = re.compile(r'(["\'`])([^\n\r]*?/api/[^\n\r]*?)\1')
_POST_HELPER_RE = re.compile(r"\b(runBridgeAction|startAsyncOfficeAction)\s*\(\s*$")
_METHOD_OPTION_RE = re.compile(r'method\s*:\s*["\']([A-Z]+)["\']')
_TRAILING_QUERY_TEMPLATE_RE = re.compile(r"\$\{[^}]+\}$")


def normalize_js_api_path(raw_literal: str) -> str:
    """Normalize a JS string/template literal containing ``/api/`` to a matchable bridge path."""
    idx = raw_literal.find("/api/")
    api_part = raw_literal[idx:]
    # Remove trailing query-string template interpolation (e.g., `${q}`, `${includeApps ? "?apps=1" : ""}`)
    api_part = _TRAILING_QUERY_TEMPLATE_RE.sub("", api_part)
    # Strip literal query string
    api_part = api_part.split("?", 1)[0]
    # Replace dynamic path segments like `${encodeURIComponent(id)}` with a concrete placeholder
    api_part = re.sub(r"\$\{[^}]+\}", "placeholder", api_part)
    return api_part


def extract_ui_api_call_sites(
    js_text: str, source_label: str
) -> list[tuple[str, int, str, str]]:
    """Extract ``(source, lineno, method, normalized_path)`` call sites from JS source."""
    call_sites: list[tuple[str, int, str, str]] = []
    for match in _STRING_LITERAL_API_RE.finditer(js_text):
        literal = match.group(2)
        line_start = js_text.rfind("\n", 0, match.start()) + 1
        line_end = js_text.find("\n", match.end())
        if line_end == -1:
            line_end = len(js_text)
        line_text = js_text[line_start:line_end]
        line_prefix = js_text[line_start : match.start()].lstrip()
        if line_prefix.startswith("//") or line_prefix.startswith("*"):
            continue
        # Exclude external HTTP(S) provider default URLs (not local bridge routes)
        if re.match(r"^https?://", literal.strip()):
            continue

        normalized_path = normalize_js_api_path(literal)
        before_call = js_text[max(0, match.start() - 80) : match.start()]
        after_call = js_text[match.end() : match.end() + 260]

        method = "GET"
        if _POST_HELPER_RE.search(before_call):
            method = "POST"
        else:
            meth_match = _METHOD_OPTION_RE.search(after_call[:200])
            if meth_match is not None:
                between = after_call[: meth_match.start()]
                if ";" not in between or "const endpoint" in line_text:
                    method = meth_match.group(1).upper()

        lineno = js_text.count("\n", 0, match.start()) + 1
        call_sites.append((source_label, lineno, method, normalized_path))
    return call_sites


def find_unmatched_ui_call_sites(
    call_sites: list[tuple[str, int, str, str]],
    registry: bridge_server.BridgeRouteRegistry,
) -> list[tuple[str, int, str, str]]:
    """Return any extracted UI call sites that do not resolve in ``registry``."""
    return [site for site in call_sites if registry.resolve(site[2], site[3]) is None]


class TestBridgeUiRouteContracts(unittest.TestCase):
    """Automated contract verification between desktop UI JS files and bridge_server routes."""

    def test_all_ui_api_call_sites_match_registered_bridge_routes(self) -> None:
        registry = bridge_server.BRIDGE_API_ROUTE_REGISTRY
        all_sites: list[tuple[str, int, str, str]] = []
        modules_sites_count = 0
        for js_path in UI_CONTRACT_FILES:
            self.assertTrue(js_path.is_file(), f"Missing UI file: {js_path}")
            rel_label = str(js_path.relative_to(REPO_ROOT))
            sites = extract_ui_api_call_sites(
                js_path.read_text(encoding="utf-8"), rel_label
            )
            if js_path.name == "mcp_app_host.js":
                self.assertGreater(
                    len(sites), 0, f"Expected /api/ call sites in {rel_label}"
                )
            else:
                modules_sites_count += len(sites)
            all_sites.extend(sites)

        self.assertGreater(
            modules_sites_count, 0, "Expected /api/ call sites in desktop/ui/modules/"
        )

        # Positive sanity check: ensure we extracted the expected broad UI surface
        self.assertGreaterEqual(len(all_sites), 250)

        unmatched = find_unmatched_ui_call_sites(all_sites, registry)
        self.assertEqual(
            unmatched,
            [],
            f"UI /api/ call sites do not match any registered bridge route: {unmatched}",
        )

    def test_negative_control_detects_unmatched_ui_fetch_route(self) -> None:
        registry = bridge_server.BRIDGE_API_ROUTE_REGISTRY
        synthetic_js = (
            "async function brokenCall() {\n"
            '  return fetch(`${API_BASE}/api/does_not_exist_in_bridge`, { method: "POST" });\n'
            "}\n"
        )
        sites = extract_ui_api_call_sites(synthetic_js, "synthetic.js")
        self.assertEqual(len(sites), 1)
        unmatched = find_unmatched_ui_call_sites(sites, registry)
        self.assertEqual(
            unmatched,
            [("synthetic.js", 2, "POST", "/api/does_not_exist_in_bridge")],
        )

    def test_uncalled_exact_bridge_routes_match_explicit_disposition_audit(
        self,
    ) -> None:
        registry = bridge_server.BRIDGE_API_ROUTE_REGISTRY
        called_exact: set[tuple[str, str]] = set()
        for js_path in UI_CONTRACT_FILES:
            rel_label = str(js_path.relative_to(REPO_ROOT))
            for _, _, method, path in extract_ui_api_call_sites(
                js_path.read_text(encoding="utf-8"), rel_label
            ):
                spec = registry.resolve(method, path)
                if spec is not None and not spec.is_prefix:
                    called_exact.add((spec.method, spec.path))

        all_exact = set(registry.exact_routes().keys())
        uncalled_exact = all_exact - called_exact
        recorded_dispositions = set(UNCALLED_EXACT_ROUTE_DISPOSITIONS.keys())

        undocumented_uncalled = sorted(uncalled_exact - recorded_dispositions)
        stale_dispositions = sorted(recorded_dispositions - uncalled_exact)

        self.assertEqual(
            undocumented_uncalled,
            [],
            "New uncalled exact bridge routes lack an explicit disposition entry: "
            f"{undocumented_uncalled}",
        )
        self.assertEqual(
            stale_dispositions,
            [],
            "Disposition table contains routes that are now called or removed: "
            f"{stale_dispositions}",
        )


class TestBridgeRouteSchemaAndErrorContracts(unittest.TestCase):
    """Live loopback HTTP and SSE schema contract tests with negative controls."""

    server: ThreadingHTTPServer
    thread: threading.Thread
    port: int

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        cls.port = int(cls.server.server_address[1])
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3.0)

    def _raw_post(
        self,
        path: str,
        payload: Any,
        *,
        include_token: bool = True,
        raw_bytes: bytes | None = None,
    ) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5.0)
        try:
            body_bytes = (
                raw_bytes
                if raw_bytes is not None
                else json.dumps(payload).encode("utf-8")
            )
            headers = {
                "Host": f"127.0.0.1:{self.port}",
                "Content-Type": "application/json",
                "Content-Length": str(len(body_bytes)),
            }
            if include_token:
                headers["X-HUGUR-Token"] = bridge_server.PAI_BRIDGE_TOKEN
            conn.request("POST", path, body=body_bytes, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw)
        finally:
            conn.close()

    def _raw_get(
        self, path: str, *, include_token: bool = True
    ) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5.0)
        try:
            headers = {"Host": f"127.0.0.1:{self.port}"}
            if include_token:
                headers["X-HUGUR-Token"] = bridge_server.PAI_BRIDGE_TOKEN
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw)
        finally:
            conn.close()

    def _assert_validation_400(
        self, status: int, body: dict[str, Any], expected_field: str
    ) -> None:
        self.assertEqual(status, 400, f"Expected HTTP 400, got {status}: {body}")
        self.assertIs(body.get("success"), False)
        self.assertIsInstance(body.get("error"), str)
        self.assertTrue(body["error"])
        self.assertEqual(body.get("error_code"), "validation_error")
        field_errors = body.get("field_errors")
        self.assertIsInstance(field_errors, list)
        self.assertGreater(len(field_errors), 0)
        fields = [fe.get("field") for fe in field_errors if isinstance(fe, dict)]
        self.assertIn(
            expected_field,
            fields,
            f"Expected field '{expected_field}' in field_errors: {field_errors}",
        )

    def test_eight_numeric_cast_routes_reject_malformed_inputs_with_http_400_and_zero_socket_drops(
        self,
    ) -> None:
        probes: list[tuple[str, str, list[Any]]] = [
            (
                "/api/skills/optimize",
                "max_rounds",
                ["bad", "", [1], {"a": 1}, True, 0, 99],
            ),
            (
                "/api/skills/optimize",
                "max_model_calls",
                ["bad", [2], {"a": 1}, False, 0],
            ),
            (
                "/api/finetune/dataset",
                "max_examples",
                ["bad", "", [5], {"n": 5}, True, 1],
            ),
            (
                "/api/finetune/build_splits",
                "max_examples",
                ["bad", [5], {"n": 5}, True, 1],
            ),
            (
                "/api/finetune/generate",
                "max_steps",
                ["bad", "", [10], {"n": 10}, True, 0],
            ),
            ("/api/finetune/generate", "lora_r", ["bad", [8], {"r": 8}, False, 0]),
            ("/api/graph/query", "depth", ["bad", "", [2], {"d": 2}, True, 0]),
            ("/api/graph/query", "token_budget", ["bad", [500], {"b": 500}, True, 1]),
            ("/api/graph/affected", "hops", ["bad", "", [2], {"h": 2}, True, 0]),
            ("/api/desktop/state", "max_nodes", ["bad", "", [80], {"m": 80}, True, 0]),
            (
                "/api/desktop/verify_webapp",
                "timeout_sec",
                ["bad", "", [5], {"t": 5}, True, 0],
            ),
        ]
        for path, field_name, bad_values in probes:
            for bad_val in bad_values:
                with self.subTest(path=path, field=field_name, value=bad_val):
                    status, body = self._raw_post(path, {field_name: bad_val})
                    self._assert_validation_400(status, body, field_name)

    def test_send_error_response_includes_success_false_across_4xx_errors(self) -> None:
        # Missing API token -> 403
        st_403, body_403 = self._raw_get("/api/status", include_token=False)
        self.assertEqual(st_403, 403)
        self.assertIs(body_403.get("success"), False)
        self.assertTrue(body_403.get("error"))

        # Unknown route -> 404
        st_404, body_404 = self._raw_get("/api/does_not_exist_contract_probe")
        self.assertEqual(st_404, 404)
        self.assertIs(body_404.get("success"), False)
        self.assertTrue(body_404.get("error"))

        # Malformed JSON body -> 400
        st_400, body_400 = self._raw_post(
            "/api/desktop/state", None, raw_bytes=b"{not-valid-json"
        )
        self.assertEqual(st_400, 400)
        self.assertIs(body_400.get("success"), False)
        self.assertTrue(body_400.get("error"))

    def test_dispatch_translates_uncaught_handler_exception_to_sanitized_http_500(
        self,
    ) -> None:
        from desktop.bridge.router import RouteRegistry

        router = RouteRegistry()

        def _crashing_handler(_req: Any, _ctx: Any) -> None:
            raise RuntimeError("sensitive-internal-stack-secret")

        router.register(
            "POST",
            "/api/test/crash",
            _crashing_handler,
            require_token=False,
            enforce_workspace=False,
        )

        sent: list[tuple[int, str, str | None]] = []

        class _FakeHandler:
            path = "/api/test/crash"
            headers: dict[str, str] = {}
            _response_started = False

            def _validate_request(self) -> bool:
                return True

            def _read_json_body(self, max_bytes: int | None = None) -> dict[str, Any]:
                return {}

            def _send_error_response(
                self,
                code: int,
                message: str,
                *,
                error_code: str | None = None,
                field_errors: list[dict[str, Any]] | None = None,
            ) -> None:
                sent.append((code, message, error_code))

        router.dispatch(_FakeHandler(), "POST")
        self.assertEqual(sent, [(500, "Internal server error.", "internal_error")])

    def test_bridge_event_bus_and_sse_contracts_reject_unknown_and_drifted_payloads(
        self,
    ) -> None:
        bus = BridgeEventBus()
        fixtures = export_sse_fixtures()
        for ev_name in ("chat_job", "cowork", "memory", "office", "update", "health"):
            matching = [
                f["payload"]
                for f in fixtures["streams"]["/api/events/stream"]
                if f["event"] == ev_name
            ]
            self.assertEqual(len(matching), 1)
            seq = bus.publish(ev_name, matching[0])
            self.assertGreater(seq, 0)

        # Negative control 1: unknown event type fails in test/strict mode
        with self.assertRaises(ContractValidationError):
            bus.publish("unknown_drifted_event", {"ok": True})

        # Negative control 2: missing required key on cowork fails
        with self.assertRaises(ContractValidationError):
            bus.publish("cowork", {"status": "RUNNING"})

        # Negative control 3: drifted snapshot frame missing required section fails
        with self.assertRaises(ContractValidationError):
            validate_sse_event(
                "snapshot",
                {"mode": "foreground", "health": {}},
                stream="/api/events/stream",
                strict=True,
            )

        # Negative control 4: telemetry frame missing state fails
        with self.assertRaises(ContractValidationError):
            validate_sse_event(
                "telemetry",
                {"vram_used_mb": 1024},
                stream="/api/system/runtime_stream",
                strict=True,
            )

    def test_contract_manifest_export_is_deterministic_and_complete(self) -> None:
        m1 = export_contract_manifest(BRIDGE_ROUTER)
        m2 = export_contract_manifest(BRIDGE_ROUTER)
        self.assertEqual(json.dumps(m1, sort_keys=True), json.dumps(m2, sort_keys=True))

        typed_patterns = {(r["method"], r["pattern"]) for r in m1["typed_routes"]}
        expected_eight = {
            ("POST", "/api/skills/optimize"),
            ("POST", "/api/finetune/dataset"),
            ("POST", "/api/finetune/build_splits"),
            ("POST", "/api/finetune/generate"),
            ("POST", "/api/graph/query"),
            ("POST", "/api/graph/affected"),
            ("POST", "/api/desktop/state"),
            ("POST", "/api/desktop/verify_webapp"),
        }
        self.assertTrue(expected_eight.issubset(typed_patterns))

        sse_streams = set(m1["sse"]["streams"].keys())
        self.assertEqual(
            sse_streams,
            {
                "/api/events/stream",
                "/api/system/runtime_stream",
                "/api/chat/stream",
                "/api/logs/stream",
                "/api/hub/queue/stream",
                "/api/models/pull",
            },
        )


if __name__ == "__main__":
    unittest.main()
