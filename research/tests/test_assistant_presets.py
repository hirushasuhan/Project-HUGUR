import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
RESEARCH_DIR = REPO_ROOT / "research"
DESKTOP_DIR = REPO_ROOT / "desktop"
for p in (str(REPO_ROOT), str(RESEARCH_DIR), str(DESKTOP_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import bridge_server  # noqa: E402
from context_engine import AgentToolLoop  # noqa: E402


class TestAssistantPresetStore(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "assistant_presets.db"

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_crud_and_persistence_across_store_restarts(self):
        store = bridge_server.AssistantPresetStore(db_path=self.db_path)
        created = store.create_preset(
            {
                "name": "Security Auditor",
                "description": "Strict threat-model reviewer",
                "base_model": "llama3.2:latest",
                "system_prompt": "Always cite trust boundaries.",
                "temperature": 0.25,
                "top_p": 0.85,
                "max_tokens": 2048,
                "collection_ids": ["col_docs", "col_docs", "col_sec"],
                "mcp_server_names": ["filesystem", "github", "filesystem"],
                "source_agency_id": "security-engineer",
            }
        )
        self.assertTrue(created["id"].startswith("preset_"))
        self.assertEqual(created["name"], "Security Auditor")
        self.assertEqual(created["collection_ids"], ["col_docs", "col_sec"])
        self.assertEqual(created["mcp_server_names"], ["filesystem", "github"])
        self.assertEqual(created["source_agency_id"], "security-engineer")

        # Re-open fresh store instance to simulate bridge restart
        store_restarted = bridge_server.AssistantPresetStore(db_path=self.db_path)
        listed = store_restarted.list_presets()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["id"], created["id"])
        self.assertEqual(listed[0]["base_model"], "llama3.2:latest")

        fetched = store_restarted.get_preset(created["id"])
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched["system_prompt"], "Always cite trust boundaries.")

        updated = store_restarted.update_preset(
            created["id"],
            {
                "name": "Security Auditor v2",
                "description": "Updated",
                "base_model": "qwen2.5:7b",
                "system_prompt": "Updated prompt",
                "temperature": 5.0,  # clamped to 2.0
                "top_p": -1.0,  # out-of-range resets to safe default 0.9
                "max_tokens": 9999999,  # clamped to 131072
                "collection_ids": ["col_sec"],
                "mcp_server_names": ["github"],
            },
        )
        self.assertIsNotNone(updated)
        self.assertEqual(updated["name"], "Security Auditor v2")
        self.assertEqual(updated["temperature"], 2.0)
        self.assertEqual(updated["top_p"], 0.9)
        self.assertEqual(updated["max_tokens"], 131072)
        self.assertEqual(updated["source_agency_id"], "security-engineer")

        deleted = store_restarted.delete_preset(created["id"])
        self.assertTrue(deleted)
        self.assertIsNone(store_restarted.get_preset(created["id"]))
        self.assertFalse(store_restarted.delete_preset(created["id"]))

    def test_negative_controls_invalid_name_and_id(self):
        store = bridge_server.AssistantPresetStore(db_path=self.db_path)
        with self.assertRaises(ValueError):
            store.create_preset({"name": "   "})
        self.assertIsNone(store.get_preset("../etc/passwd"))
        with self.assertRaises(ValueError):
            store.update_preset("../etc/passwd", {"name": "X"})
        self.assertFalse(store.delete_preset("../etc/passwd"))
        self.assertIsNone(
            bridge_server._parse_preset_id_from_path("/api/presets/../foo")
        )
        self.assertIsNone(bridge_server._parse_preset_id_from_path("/api/presets/a/b"))
        self.assertIsNone(bridge_server._parse_preset_id_from_path("/api/presets/"))
        self.assertEqual(
            bridge_server._parse_preset_id_from_path("/api/presets/preset_abc123"),
            "preset_abc123",
        )


class TestAssistantPresetsHTTPAPI(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "http_presets.db"
        self.store = bridge_server.AssistantPresetStore(db_path=self.db_path)
        self._store_patcher = mock.patch.object(
            bridge_server, "_assistant_preset_store", self.store
        )
        self._store_patcher.start()

        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.token = bridge_server.PAI_BRIDGE_TOKEN

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self._store_patcher.stop()
        self.tmpdir.cleanup()

    def _request(self, method: str, path: str, body=None, auth: bool = True):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {
            "Host": f"127.0.0.1:{self.port}",
            "Origin": f"http://127.0.0.1:{self.port}",
        }
        if auth:
            headers["X-PAI-Token"] = self.token
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(payload))
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        resp_headers = dict(resp.getheaders())
        conn.close()
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = {"raw": raw}
        return resp.status, resp_headers, parsed

    def test_workspace_policy_registry_covers_all_preset_routes(self):
        for method, path in (
            ("GET", "/api/presets"),
            ("POST", "/api/presets"),
            ("GET", "/api/presets/preset_123"),
            ("PUT", "/api/presets/preset_123"),
            ("DELETE", "/api/presets/preset_123"),
        ):
            policy = bridge_server.get_bridge_route_workspace_policy(method, path)
            self.assertEqual(
                policy,
                bridge_server._WORKSPACE_FREE_POLICY,
                f"Expected workspace-free policy for {method} {path}",
            )

    def test_cors_options_advertises_put(self):
        status, headers, _ = self._request(
            "OPTIONS", "/api/presets/preset_123", auth=False
        )
        self.assertIn(status, (200, 204))
        allow_methods = headers.get("Access-Control-Allow-Methods", "")
        self.assertIn("PUT", allow_methods)
        self.assertIn("DELETE", allow_methods)

    def test_http_crud_roundtrip(self):
        status, _, data = self._request("GET", "/api/presets")
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["presets"], [])

        status, _, created = self._request(
            "POST",
            "/api/presets",
            body={
                "name": "Local Coder",
                "description": "Concise refactoring assistant",
                "base_model": "auto:smart",
                "system_prompt": "Return minimal unified diffs.",
                "temperature": 0.2,
                "top_p": 0.9,
                "max_tokens": 1024,
                "collection_ids": ["col_a"],
                "mcp_server_names": ["git"],
            },
        )
        self.assertEqual(status, 201)
        self.assertTrue(created["success"])
        pid = created["preset"]["id"]

        status, _, single = self._request("GET", f"/api/presets/{pid}")
        self.assertEqual(status, 200)
        self.assertEqual(single["preset"]["name"], "Local Coder")

        status, _, updated = self._request(
            "PUT",
            f"/api/presets/{pid}",
            body={
                "name": "Local Coder Pro",
                "base_model": "auto:fast",
                "system_prompt": "Be concise.",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(updated["preset"]["name"], "Local Coder Pro")
        self.assertEqual(updated["preset"]["base_model"], "auto:fast")

        status, _, deleted = self._request("DELETE", f"/api/presets/{pid}")
        self.assertEqual(status, 200)
        self.assertTrue(deleted["success"])

        status, _, missing = self._request("GET", f"/api/presets/{pid}")
        self.assertEqual(status, 404)
        self.assertFalse(missing["success"])

    def test_negative_controls_auth_and_invalid_ids(self):
        # Unauthenticated calls must fail closed with 403
        for method, path, body in (
            ("GET", "/api/presets", None),
            ("POST", "/api/presets", {"name": "NoAuth"}),
            ("PUT", "/api/presets/preset_1", {"name": "NoAuth"}),
            ("DELETE", "/api/presets/preset_1", None),
        ):
            status, _, _ = self._request(method, path, body=body, auth=False)
            self.assertEqual(
                status, 403, f"Expected 403 for unauthenticated {method} {path}"
            )

        # Invalid/traversal IDs must fail with 400
        for method, path, body in (
            ("GET", "/api/presets/bad..id", None),
            ("PUT", "/api/presets/bad..id", {"name": "Bad"}),
            ("DELETE", "/api/presets/bad..id", None),
        ):
            status, _, data = self._request(method, path, body=body, auth=True)
            self.assertEqual(status, 400, f"Expected 400 for {method} {path}")
            self.assertFalse(data.get("success", True))

        # Empty name on POST must fail with 400
        status, _, data = self._request("POST", "/api/presets", body={"name": ""})
        self.assertEqual(status, 400)
        self.assertFalse(data.get("success", True))


class _DummyToolIndex:
    def search_tools(self, query="", server=None):
        items = [
            {"server": "allowed_srv", "name": "list_files", "description": "List"},
            {"server": "blocked_srv", "name": "exec_cmd", "description": "Exec"},
        ]
        if server:
            return [i for i in items if i["server"] == server]
        return items

    def describe_tool(self, server, tool_name):
        return {"server": server, "name": tool_name, "inputSchema": {}}


class _DummyMCPHub:
    def __init__(self, clients):
        self._clients = clients
        self.tool_index = _DummyToolIndex()
        self.executed = []
        self.read_resources = []

    def get_live_clients(self):
        return dict(self._clients)

    def execute_tool(self, server, tool_name, arguments, confirm_fn=None):
        self.executed.append((server, tool_name, arguments))
        return {"ok": True, "server": server, "tool": tool_name}

    def read_resource(self, server, uri):
        self.read_resources.append((server, uri))
        return {"ok": True, "server": server, "uri": uri}


class TestAgentToolLoopMCPAllowlist(unittest.TestCase):
    def test_allowed_servers_blocks_non_allowlisted_servers_fail_closed(self):
        hub = _DummyMCPHub({"allowed_srv": object(), "blocked_srv": object()})
        turns = [
            '<tool_call>{"tool":"pai_search_tools","args":{"query":"all"}}</tool_call>',
            '<tool_call>{"tool":"pai_describe_tool","args":{"server":"blocked_srv","tool_name":"exec_cmd"}}</tool_call>',
            '<tool_call>{"tool":"pai_call_tool","args":{"server":"blocked_srv","tool_name":"exec_cmd","arguments":{}}}</tool_call>',
            '<tool_call>{"tool":"pai_read_resource","args":{"server":"blocked_srv","uri":"file:///secret"}}</tool_call>',
            "Final safe answer.",
        ]
        seen_prompts = []

        def fake_llm(_sys, user):
            seen_prompts.append(user)
            return True, turns.pop(0)

        loop = AgentToolLoop(
            hub=hub,
            llm_fn=fake_llm,
            max_turns=6,
            allowed_servers=["allowed_srv"],
        )
        outcome = loop.run(system_prompt="sys", user_prompt="test")
        self.assertEqual(outcome.final_reply, "Final safe answer.")
        # blocked_srv must NEVER be executed or read
        self.assertEqual(hub.executed, [])
        self.assertEqual(hub.read_resources, [])
        # Tool search observation must only include allowed_srv, never blocked_srv
        history_text = "\n".join(seen_prompts)
        self.assertIn("allowed_srv", history_text)
        self.assertIn("not in the active preset allowlist", history_text)


class TestChatPipelinePresetResolution(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "chat_presets.db"
        self.store = bridge_server.AssistantPresetStore(db_path=self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_missing_model_falls_back_to_auto_and_warns_and_applies_prompt_and_sampling(
        self,
    ):
        preset = self.store.create_preset(
            {
                "name": "Missing Model Preset",
                "base_model": "nonexistent-model:99b",
                "system_prompt": "Always answer in bullet points.",
                "temperature": 0.15,
                "top_p": 0.8,
                "max_tokens": 512,
                "collection_ids": ["col_missing"],
                "mcp_server_names": ["enabled_srv", "disabled_srv"],
            }
        )

        captured = {}

        def fake_local_failover(
            target_local,
            installed_names,
            prompt,
            temperature=0.7,
            top_p=None,
            max_tokens=None,
            **kwargs,
        ):
            captured["target_local"] = target_local
            captured["prompt"] = prompt
            captured["temperature"] = temperature
            captured["top_p"] = top_p
            captured["max_tokens"] = max_tokens
            return True, "Synthetic preset reply.", target_local

        class _FakeRAG:
            def list_collections(self):
                return [{"id": "col_existing", "name": "Existing"}]

            def get_document(self, _doc_id):
                return None

        fake_mcp_servers = [
            {"name": "enabled_srv", "enabled": True},
            {"name": "disabled_srv", "enabled": False},
        ]

        with (
            mock.patch.object(bridge_server, "_assistant_preset_store", self.store),
            mock.patch.object(bridge_server, "_local_rag_store", _FakeRAG()),
            mock.patch.object(
                bridge_server, "load_mcp_servers", return_value=fake_mcp_servers
            ),
            mock.patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=([{"name": "llama3.2:latest"}], None),
            ),
            mock.patch.object(
                bridge_server, "has_usable_cloud_keys", return_value=False
            ),
            mock.patch.object(bridge_server, "is_internet_enabled", return_value=False),
            mock.patch.object(
                bridge_server,
                "_execute_local_with_failover",
                side_effect=fake_local_failover,
            ),
        ):
            handler = bridge_server.PAIBridgeHandler.__new__(
                bridge_server.PAIBridgeHandler
            )
            result = handler._execute_chat_pipeline_sync(
                {
                    "prompt": "Hello preset",
                    "model": "auto",
                    "preset_id": preset["id"],
                    "session_id": f"test_preset_{os.getpid()}",
                    "use_internet": False,
                    "use_factcheck": False,
                    "use_mcp": False,
                },
                task_id=None,
            )

        self.assertTrue(result.get("success"), f"Unexpected failure: {result}")
        self.assertEqual(result.get("preset_id"), preset["id"])
        self.assertEqual(result.get("preset_name"), "Missing Model Preset")
        warnings = result.get("preset_warnings") or []
        self.assertTrue(
            any("nonexistent-model:99b" in w for w in warnings),
            f"Expected missing model warning in {warnings}",
        )
        self.assertTrue(
            any("col_missing" in w for w in warnings),
            f"Expected missing collection warning in {warnings}",
        )
        self.assertIn("Always answer in bullet points.", captured.get("prompt", ""))
        self.assertAlmostEqual(captured.get("temperature"), 0.15, places=3)
        self.assertAlmostEqual(captured.get("top_p"), 0.8, places=3)
        self.assertEqual(captured.get("max_tokens"), 512)


if __name__ == "__main__":
    unittest.main()
