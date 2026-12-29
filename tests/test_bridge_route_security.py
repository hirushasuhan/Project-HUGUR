"""Bridge route registry parity and unified PATCH/DELETE workspace gate security tests.

Verifies:
1. 100% parity between ``BRIDGE_API_ROUTE_REGISTRY``, AST-discovered routes,
   ``BRIDGE_API_WORKSPACE_POLICIES``, and ``BRIDGE_API_WORKSPACE_PREFIX_POLICIES``
   across all five HTTP verbs (GET, POST, PUT, PATCH, DELETE) with zero dead policies.
2. Fail-fast validation in ``BridgeRouteRegistry.register()`` (negative controls).
3. Fail-closed ``DELETE /api/models/gguf_roots`` model-root boundary enforcement
   across query string, JSON body, and query+body smuggling.
4. Fail-closed unmapped ``PATCH``/``DELETE`` routes returning HTTP 403 before 404.
5. Active ``DELETE /api/presets/`` policy enforcement through ``_dispatch_api_request``.
"""

from __future__ import annotations

import ast
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from desktop import bridge_server  # noqa: E402


class TestBridgeRouteRegistryAndUnifiedWorkspaceGate(unittest.TestCase):
    """Unified declarative route registry, policy parity, and PATCH/DELETE fail-closed gate."""

    def setUp(self):
        self._orig_token = bridge_server.PAI_BRIDGE_TOKEN
        self._orig_hugur_token = bridge_server.HUGUR_BRIDGE_TOKEN
        self.token = "test-unified-bridge-gate-token-99"
        bridge_server.PAI_BRIDGE_TOKEN = self.token
        bridge_server.HUGUR_BRIDGE_TOKEN = self.token
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5.0)
        bridge_server.PAI_BRIDGE_TOKEN = self._orig_token
        bridge_server.HUGUR_BRIDGE_TOKEN = self._orig_hugur_token

    def _request(
        self,
        method: str,
        path: str,
        body: object = None,
        *,
        include_token: bool = True,
    ):
        headers = {
            "Host": f"127.0.0.1:{self.port}",
            "Origin": f"http://127.0.0.1:{self.port}",
        }
        if include_token:
            headers["X-PAI-Token"] = self.token
        raw_body = None
        if body is not None:
            raw_body = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(raw_body))
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=raw_body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = {"raw": raw}
            return resp.status, parsed
        finally:
            conn.close()

    def test_route_registry_parity_all_methods_and_zero_dead_policies(self):
        src_path = REPO_ROOT / "desktop" / "bridge_server.py"
        tree = ast.parse(src_path.read_text(encoding="utf-8"), filename=str(src_path))

        dispatch_methods = {
            "_dispatch_registered_get_route": "GET",
            "_dispatch_registered_post_route": "POST",
        }
        discovered_exact: set[tuple[str, str]] = set()
        discovered_prefixes: set[tuple[str, str]] = set()

        for node in tree.body:
            if not (isinstance(node, ast.ClassDef) and node.name == "PAIBridgeHandler"):
                continue
            for item in node.body:
                if not isinstance(item, ast.FunctionDef):
                    continue
                if item.name in ("do_PUT", "do_PATCH", "do_DELETE", "do_POST"):
                    calls = [
                        sub.func.attr
                        for sub in ast.walk(item)
                        if isinstance(sub, ast.Call)
                        and isinstance(sub.func, ast.Attribute)
                    ]
                    self.assertIn(
                        "_dispatch_api_request",
                        calls,
                        f"{item.name} must delegate through _dispatch_api_request",
                    )
                method = dispatch_methods.get(item.name)
                if not method:
                    continue
                for sub in ast.walk(item):
                    if isinstance(sub, ast.Compare):
                        if isinstance(sub.left, ast.Name) and sub.left.id == "path":
                            for comp in sub.comparators:
                                if (
                                    isinstance(comp, ast.Constant)
                                    and isinstance(comp.value, str)
                                    and comp.value.startswith("/api/")
                                ):
                                    discovered_exact.add((method, comp.value))
                                elif isinstance(comp, (ast.Tuple, ast.List, ast.Set)):
                                    for elt in comp.elts:
                                        if (
                                            isinstance(elt, ast.Constant)
                                            and isinstance(elt.value, str)
                                            and elt.value.startswith("/api/")
                                        ):
                                            discovered_exact.add((method, elt.value))
                    elif (
                        isinstance(sub, ast.Call)
                        and isinstance(sub.func, ast.Attribute)
                        and sub.func.attr == "startswith"
                        and isinstance(sub.func.value, ast.Name)
                        and sub.func.value.id == "path"
                        and sub.args
                        and isinstance(sub.args[0], ast.Constant)
                        and isinstance(sub.args[0].value, str)
                        and sub.args[0].value.startswith("/api/")
                        and sub.args[0].value != "/api/"
                    ):
                        discovered_prefixes.add((method, sub.args[0].value))

        registry = bridge_server.BRIDGE_API_ROUTE_REGISTRY
        reg_exact = set(registry.exact_routes().keys())
        reg_prefixes = {(s.method, s.path) for s in registry.prefix_routes()}

        # Every AST-discovered GET/POST route must be in the registry
        self.assertEqual(sorted(discovered_exact - reg_exact), [])
        self.assertEqual(sorted(discovered_prefixes - reg_prefixes), [])

        # Exact parity between registry and exported policy tables (zero dead policies)
        self.assertEqual(
            set(bridge_server.BRIDGE_API_WORKSPACE_POLICIES.keys()), reg_exact
        )
        self.assertEqual(
            {(m, p) for m, p, _ in bridge_server.BRIDGE_API_WORKSPACE_PREFIX_POLICIES},
            reg_prefixes,
        )

        # All 4 previously unlisted routes + activated DELETE /api/presets/ must be present
        self.assertIn(("DELETE", "/api/models/gguf_roots"), reg_exact)
        self.assertEqual(
            bridge_server.get_bridge_route_workspace_policy(
                "DELETE", "/api/models/gguf_roots"
            ).mode,
            "model_root",
        )
        self.assertIn(("DELETE", "/api/rag/collections"), reg_exact)
        self.assertIn(("DELETE", "/api/sessions/"), reg_prefixes)
        self.assertIn(("PATCH", "/api/sessions/"), reg_prefixes)
        self.assertIn(("DELETE", "/api/presets/"), reg_prefixes)

        # Every registered handler method must exist on PAIBridgeHandler
        for spec in registry.all_routes():
            self.assertTrue(
                hasattr(bridge_server.PAIBridgeHandler, spec.handler),
                f"Registered handler {spec.handler} missing on PAIBridgeHandler",
            )

        # Custom body limits bound declaratively
        self.assertEqual(
            registry.resolve("POST", "/api/chat/parse_file").max_body_bytes,
            bridge_server._MAX_PARSE_FILE_BODY,
        )
        self.assertEqual(
            registry.resolve("POST", "/api/sessions/import").max_body_bytes,
            bridge_server._MAX_SESSION_IMPORT_BODY,
        )

    def test_route_registry_negative_controls_reject_invalid_registrations(self):
        reg = bridge_server.BridgeRouteRegistry()
        free = bridge_server._WORKSPACE_FREE_POLICY

        # Reject missing / non-WorkspaceRoutePolicy
        with self.assertRaises(TypeError):
            reg.register(
                bridge_server.BridgeRouteSpec(
                    method="POST",
                    path="/api/test/bad_policy",
                    handler="_handle_status",
                    policy=None,  # type: ignore[arg-type]
                )
            )

        # Reject invalid mode
        with self.assertRaises(ValueError):
            reg.register(
                bridge_server.BridgeRouteSpec(
                    method="POST",
                    path="/api/test/bad_mode",
                    handler="_handle_status",
                    policy=bridge_server.WorkspaceRoutePolicy(mode="allow_all"),
                )
            )

        # Reject workspace/model_root policy without parameter names
        with self.assertRaises(ValueError):
            reg.register(
                bridge_server.BridgeRouteSpec(
                    method="DELETE",
                    path="/api/test/no_params",
                    handler="_handle_status",
                    policy=bridge_server.WorkspaceRoutePolicy(mode="model_root"),
                )
            )

        # Reject duplicate exact route registration
        valid_spec = bridge_server.BridgeRouteSpec(
            method="GET",
            path="/api/test/unique",
            handler="_handle_status",
            policy=free,
        )
        reg.register(valid_spec)
        with self.assertRaises(ValueError):
            reg.register(valid_spec)

    def test_delete_gguf_roots_rejects_outside_model_roots_query_and_body(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            approved_dir = root / "approved_models"
            approved_dir.mkdir()
            outside_dir = root / "outside_secret_dir"
            outside_dir.mkdir()
            index_file = root / "gguf_index.json"
            isolated_indexer = bridge_server._model_hub_mod.LocalGGUFIndexer(
                index_path=index_file
            )
            add_res = isolated_indexer.add_watch_folder(str(approved_dir))
            self.assertTrue(add_res["success"])

            with (
                patch.dict(os.environ, {"PAI_CONFIG_DIR": td}),
                patch.object(bridge_server, "_gguf_indexer", isolated_indexer),
                patch.object(
                    bridge_server,
                    "get_model_storage_path",
                    return_value=str(root / "storage"),
                ),
            ):
                # Negative control 1: out-of-root path via query string -> 403
                st_q, payload_q = self._request(
                    "DELETE",
                    f"/api/models/gguf_roots?path={urllib.parse.quote(str(outside_dir))}",
                )
                self.assertEqual(st_q, 403)
                self.assertFalse(payload_q.get("success", True))

                # Negative control 2: out-of-root path via JSON body -> 403
                st_b, payload_b = self._request(
                    "DELETE",
                    "/api/models/gguf_roots",
                    {"path": str(outside_dir)},
                )
                self.assertEqual(st_b, 403)
                self.assertFalse(payload_b.get("success", True))

                # Negative control 3: query+body smuggling (valid query, evil body) -> 403
                st_s, payload_s = self._request(
                    "DELETE",
                    f"/api/models/gguf_roots?path={urllib.parse.quote(str(approved_dir))}",
                    {"path": str(outside_dir)},
                )
                self.assertEqual(st_s, 403)
                self.assertFalse(payload_s.get("success", True))

                # Positive control 1: approved root via JSON body -> 200
                st_ok_b, payload_ok_b = self._request(
                    "DELETE",
                    "/api/models/gguf_roots",
                    {"path": str(approved_dir)},
                )
                self.assertEqual(st_ok_b, 200)
                self.assertTrue(payload_ok_b.get("success"))

                # Re-add and verify positive control 2: approved root via query string -> 200
                self.assertTrue(
                    isolated_indexer.add_watch_folder(str(approved_dir))["success"]
                )
                st_ok_q, payload_ok_q = self._request(
                    "DELETE",
                    f"/api/models/gguf_roots?path={urllib.parse.quote(str(approved_dir))}",
                )
                self.assertEqual(st_ok_q, 200)
                self.assertTrue(payload_ok_q.get("success"))

    def test_unmapped_patch_and_delete_routes_fail_closed_before_404(self):
        with tempfile.TemporaryDirectory() as td:
            outside_dir = Path(td) / "unregistered_outside_dir"
            outside_dir.mkdir()

            with patch.dict(os.environ, {"PAI_CONFIG_DIR": td}):
                # Unmapped PATCH with out-of-workspace JSON body -> 403 fail closed (not 404)
                st_patch, body_patch = self._request(
                    "PATCH",
                    "/api/unmapped_mutation_endpoint",
                    {"project_path": str(outside_dir)},
                )
                self.assertEqual(st_patch, 403)
                self.assertFalse(body_patch.get("success", True))

                # Unmapped DELETE with out-of-workspace query param -> 403 fail closed (not 404)
                st_del_q, body_del_q = self._request(
                    "DELETE",
                    f"/api/unmapped_mutation_endpoint?path={urllib.parse.quote(str(outside_dir))}",
                )
                self.assertEqual(st_del_q, 403)
                self.assertFalse(body_del_q.get("success", True))

                # Unmapped DELETE with out-of-workspace JSON body -> 403 fail closed (not 404)
                st_del_b, body_del_b = self._request(
                    "DELETE",
                    "/api/unmapped_mutation_endpoint",
                    {"workspace_dir": str(outside_dir)},
                )
                self.assertEqual(st_del_b, 403)
                self.assertFalse(body_del_b.get("success", True))

                # Missing API token on PATCH/DELETE -> 403
                st_no_tok_p, _ = self._request(
                    "PATCH",
                    "/api/sessions/s1/turns/t1",
                    {"content": "hello"},
                    include_token=False,
                )
                self.assertEqual(st_no_tok_p, 403)
                st_no_tok_d, _ = self._request(
                    "DELETE",
                    "/api/presets/nonexistent",
                    include_token=False,
                )
                self.assertEqual(st_no_tok_d, 403)

    def test_delete_presets_policy_active_through_shared_dispatch_pipeline(self):
        observed: list[tuple[str, str]] = []
        orig_gate = bridge_server.PAIBridgeHandler._enforce_workspace_boundary

        def _spy_gate(handler_self, method, path, **kwargs):
            observed.append((method, path))
            return orig_gate(handler_self, method, path, **kwargs)

        with patch.object(
            bridge_server.PAIBridgeHandler,
            "_enforce_workspace_boundary",
            _spy_gate,
        ):
            st, payload = self._request("DELETE", "/api/presets/missing_preset_id_xyz")
            self.assertEqual(st, 404)
            self.assertFalse(payload.get("success", True))
            self.assertIn(
                ("DELETE", "/api/presets/missing_preset_id_xyz"),
                observed,
                "DELETE /api/presets/ must invoke _enforce_workspace_boundary",
            )


if __name__ == "__main__":
    unittest.main()
