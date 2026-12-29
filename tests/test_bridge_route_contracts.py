"""UI-to-bridge HTTP API contract tests and uncalled-route disposition audit.

Extracts every ``/api/`` call site from ``desktop/ui/app.js`` and
``desktop/ui/mcp_app_host.js``, verifies that 100% of UI call sites resolve to a
registered route in ``desktop.bridge_server.BRIDGE_API_ROUTE_REGISTRY``, includes
negative controls proving unmatched UI routes fail, and audits exact bridge
routes with no caller in those two UI entrypoints against an explicit
disposition table.
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from desktop import bridge_server  # noqa: E402

UI_CONTRACT_FILES: tuple[Path, ...] = (
    *sorted((REPO_ROOT / "desktop" / "ui" / "modules").rglob("*.js")),
    REPO_ROOT / "desktop" / "ui" / "mcp_app_host.js",
)

# Explicit disposition list for exact bridge routes that have no direct caller
# in desktop/ui/app.js or desktop/ui/mcp_app_host.js. Any newly added uncalled
# route must be explicitly classified here or wired to the UI.
UNCALLED_EXACT_ROUTE_DISPOSITIONS: dict[tuple[str, str], str] = {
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
    ("POST", "/api/openui/tool_call"): "external_runtime_caller_openui_host_js",
    ("POST", "/api/projects/validate_path"): "review_candidate_projects_api",
    ("POST", "/api/skills/learn_from_chat"): "review_candidate_skills_api",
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


if __name__ == "__main__":
    unittest.main()
