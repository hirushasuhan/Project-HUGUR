#!/usr/bin/env python3
"""Unit tests (including negative controls) for desktop/scripts/validate_bridge_routes.py."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from desktop.bridge.router import RouteRegistry
from desktop.scripts.validate_bridge_routes import (
    ALLOWED_DYNAMIC_URL_EXPRESSIONS,
    extract_ui_route_calls,
    validate_bridge_routes,
)


def _dummy_handler(_req, _ctx) -> None:
    return None


def _make_sample_router() -> RouteRegistry:
    router = RouteRegistry()
    router.register("GET", "/api/status", _dummy_handler)
    router.register("POST", "/api/chat/submit", _dummy_handler)
    router.register("POST", "/api/presets", _dummy_handler)
    router.register(
        "PUT",
        'path.startswith("/api/presets/")',
        _dummy_handler,
        matcher=lambda p: p.startswith("/api/presets/"),
    )
    router.register(
        "POST",
        'path.startswith("/api/sessions/") and path.endswith("/archive")',
        _dummy_handler,
        matcher=lambda p: p.startswith("/api/sessions/") and p.endswith("/archive"),
    )
    router.register(
        "DELETE",
        'path.startswith("/api/sessions/") and "/turns/" in path',
        _dummy_handler,
        matcher=lambda p: p.startswith("/api/sessions/") and "/turns/" in p,
    )
    return router


class TestValidateBridgeRoutes(unittest.TestCase):
    def test_repo_ui_routes_match_bridge_router(self) -> None:
        errors, stats = validate_bridge_routes()
        self.assertEqual(errors, [], f"Unexpected bridge route errors: {errors}")
        self.assertGreaterEqual(stats["call_sites"], 220)
        self.assertGreaterEqual(stats["registered_routes"], 270)
        self.assertEqual(
            stats["allowlisted_dynamic"],
            len(ALLOWED_DYNAMIC_URL_EXPRESSIONS) + 1,
            "virtual_office.js uses `${API_BASE}${endpoint}` twice across 5 unique allowlist keys",
        )

    def test_valid_fixture_exact_dynamic_ternary_and_query_routes_pass(self) -> None:
        router = _make_sample_router()
        with tempfile.TemporaryDirectory() as td:
            ui_dir = Path(td)
            (ui_dir / "app.js").write_text(
                """
// Commented-out route should be ignored: fetch(`${API_BASE}/api/commented_out`)
const q = pathVal ? `?path=${encodeURIComponent(pathVal)}` : "";
async function run(id, turnId, editId) {
  await fetch(`${API_BASE}/api/status${q}`);
  await fetch(`${API_BASE}/api/chat/submit`, { method: "POST", body: "{}" });
  await fetch(`${API_BASE}/api/sessions/${encodeURIComponent(id)}/archive`, {
    method: "POST",
  });
  await fetch(
    `${API_BASE}/api/sessions/${encodeURIComponent(id)}/turns/${encodeURIComponent(turnId)}`,
    { method: "DELETE" }
  );
  const url = editId
    ? `${API_BASE}/api/presets/${encodeURIComponent(editId)}`
    : `${API_BASE}/api/presets`;
  const method = editId ? "PUT" : "POST";
  await fetch(url, { method });
}
""",
                encoding="utf-8",
            )
            errors, stats = validate_bridge_routes(
                ui_dir=ui_dir,
                router=router,
                allowed_dynamic_expressions={},
            )
            self.assertEqual(errors, [], f"Unexpected errors: {errors}")
            self.assertEqual(stats["call_sites"], 6)

    def test_negative_control_unknown_literal_route_fails(self) -> None:
        router = _make_sample_router()
        with tempfile.TemporaryDirectory() as td:
            ui_dir = Path(td)
            (ui_dir / "bad.js").write_text(
                "fetch(`${API_BASE}/api/does_not_exist`);\n",
                encoding="utf-8",
            )
            errors, _ = validate_bridge_routes(
                ui_dir=ui_dir,
                router=router,
                allowed_dynamic_expressions={},
            )
            self.assertTrue(
                any("GET /api/does_not_exist" in e for e in errors),
                errors,
            )

    def test_negative_control_wrong_http_method_fails(self) -> None:
        router = _make_sample_router()
        with tempfile.TemporaryDirectory() as td:
            ui_dir = Path(td)
            (ui_dir / "bad_method.js").write_text(
                'fetch(`${API_BASE}/api/status`, { method: "POST" });\n',
                encoding="utf-8",
            )
            errors, _ = validate_bridge_routes(
                ui_dir=ui_dir,
                router=router,
                allowed_dynamic_expressions={},
            )
            self.assertTrue(
                any(
                    "POST /api/status" in e
                    and "registered method(s) for path: GET" in e
                    for e in errors
                ),
                errors,
            )

    def test_negative_control_unallowlisted_dynamic_expression_fails_closed(
        self,
    ) -> None:
        router = _make_sample_router()
        with tempfile.TemporaryDirectory() as td:
            ui_dir = Path(td)
            (ui_dir / "dyn.js").write_text(
                "fetch(`${API_BASE}${dynamicEndpoint}`);\n",
                encoding="utf-8",
            )
            errors, _ = validate_bridge_routes(
                ui_dir=ui_dir,
                router=router,
                allowed_dynamic_expressions={},
            )
            self.assertTrue(
                any("unallowlisted dynamic API_BASE expression" in e for e in errors),
                errors,
            )

    def test_negative_control_stale_allowlist_entry_fails(self) -> None:
        router = _make_sample_router()
        with tempfile.TemporaryDirectory() as td:
            ui_dir = Path(td)
            (ui_dir / "ok.js").write_text(
                "fetch(`${API_BASE}/api/status`);\n",
                encoding="utf-8",
            )
            errors, _ = validate_bridge_routes(
                ui_dir=ui_dir,
                router=router,
                allowed_dynamic_expressions={
                    ("ok.js", "${API_BASE}${neverUsed}"): "stale test entry"
                },
            )
            self.assertTrue(
                any("Stale ALLOWED_DYNAMIC_URL_EXPRESSIONS entry" in e for e in errors),
                errors,
            )

    def test_negative_control_string_concatenation_unknown_route_fails(self) -> None:
        router = _make_sample_router()
        with tempfile.TemporaryDirectory() as td:
            ui_dir = Path(td)
            (ui_dir / "concat.js").write_text(
                'fetch(API_BASE + "/api/missing_concat", { method: "POST" });\n',
                encoding="utf-8",
            )
            errors, _ = validate_bridge_routes(
                ui_dir=ui_dir,
                router=router,
                allowed_dynamic_expressions={},
            )
            self.assertTrue(
                any("POST /api/missing_concat" in e for e in errors),
                errors,
            )

    def test_extract_ui_route_calls_survives_regex_literals_with_quotes(self) -> None:
        src = """
const re = /['"`]/g;
async function check() {
  await fetch(`${API_BASE}/api/status`);
}
"""
        calls = extract_ui_route_calls(src, "regex.js")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].method, "GET")
        self.assertEqual(calls[0].normalized_path, "/api/status")


if __name__ == "__main__":
    unittest.main()
