"""Regression tests for concurrent saved-server probing on POST /api/mcp/probe."""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class TestMCPSavedProbeConcurrency(unittest.TestCase):
    """End-to-end HTTP tests for POST /api/mcp/probe saved-server concurrency."""

    @classmethod
    def setUpClass(cls) -> None:
        from desktop import bridge_server

        cls.bs = bridge_server
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._cfg_path = Path(cls._tmpdir.name) / "mcp_servers.json"
        cls._vault_path = Path(cls._tmpdir.name) / "mcp_vault.json"

        cls._orig_get_cfg = bridge_server.get_mcp_config_path
        cls._orig_vault = bridge_server._mcp_vault
        cls._orig_hub = bridge_server._mcp_hub

        bridge_server.get_mcp_config_path = lambda: cls._cfg_path
        bridge_server._mcp_vault = bridge_server.MCPVaultManager(
            vault_path=cls._vault_path
        )
        bridge_server._mcp_hub = bridge_server.MCPHubManager(
            config_path=cls._cfg_path,
            vault=bridge_server._mcp_vault,
            offline_check_fn=lambda: True,
        )

        cls._server = bridge_server.ThreadingHTTPServer(
            ("127.0.0.1", 0), bridge_server.PAIBridgeHandler
        )
        cls._port = cls._server.server_address[1]
        cls._thread = threading.Thread(target=cls._server.serve_forever, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._server.shutdown()
        cls._server.server_close()
        cls.bs.get_mcp_config_path = cls._orig_get_cfg
        cls.bs._mcp_vault = cls._orig_vault
        cls.bs._mcp_hub = cls._orig_hub
        cls._tmpdir.cleanup()

    def _req(
        self, method: str, path: str, body: dict | None = None
    ) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self._port, timeout=10)
        headers = {
            "X-PAI-Token": self.bs.PAI_BRIDGE_TOKEN,
            "Host": f"127.0.0.1:{self._port}",
            "Origin": f"http://127.0.0.1:{self._port}",
        }
        payload = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            payload = json.dumps(body).encode("utf-8")
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        conn.close()
        return resp.status, json.loads(raw)

    def test_saved_servers_probe_parallel_ordered_isolated_403_filtering_and_empty(
        self,
    ) -> None:
        delay_sec = 0.15
        saved_servers = [
            {
                "name": "saved-1",
                "command": "npx -y s1",
                "transport": "stdio",
                "enabled": True,
            },
            {
                "name": "saved-fail",
                "command": "npx -y sfail",
                "transport": "stdio",
                "enabled": True,
            },
            {
                "name": "saved-2",
                "command": "npx -y s2",
                "transport": "stdio",
                "enabled": True,
            },
            {
                "name": "saved-3",
                "command": "npx -y s3",
                "transport": "stdio",
                "enabled": True,
            },
            {
                "name": "saved-disabled",
                "command": "npx -y sdisabled",
                "transport": "stdio",
                "enabled": False,
            },
        ]
        self._cfg_path.write_text(json.dumps(saved_servers), encoding="utf-8")

        # 1. Parallel overlap, speedup, deterministic order, and isolated per-server failure
        barrier = threading.Barrier(3, timeout=3.0)
        in_flight = 0
        max_in_flight = 0
        lock = threading.Lock()

        def fake_probe(
            cfg,
            secret_overrides=None,
            confirm_fn=None,
            allow_unpinned=False,
            timeout_sec=15.0,
        ):
            nonlocal in_flight, max_in_flight
            name = cfg["name"]
            with lock:
                in_flight += 1
                if in_flight > max_in_flight:
                    max_in_flight = in_flight
            try:
                if name == "saved-fail":
                    time.sleep(delay_sec)
                    raise RuntimeError("simulated saved probe failure")
                barrier.wait()
                time.sleep(delay_sec)
                return {
                    "name": name,
                    "transport": cfg.get("transport", "stdio"),
                    "ok": True,
                    "protocol_version": "2025-06-18",
                    "tools_count": 1,
                    "resources_count": 0,
                    "prompts_count": 0,
                    "tools": [],
                }
            finally:
                with lock:
                    in_flight -= 1

        with mock.patch.object(
            self.bs._mcp_hub, "probe_server_config", side_effect=fake_probe
        ):
            t0 = time.monotonic()
            st, data = self._req("POST", "/api/mcp/probe", {"confirm": True})
            elapsed = time.monotonic() - t0

        self.assertEqual(st, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["probed_count"], 4)
        self.assertGreaterEqual(max_in_flight, 3)
        # Sequential 4 * 0.15s = 0.60s; parallel should complete well under 0.50s
        self.assertLess(elapsed, 0.50)
        self.assertEqual(
            [r["name"] for r in data["results"]],
            ["saved-1", "saved-fail", "saved-2", "saved-3"],
        )
        self.assertTrue(data["results"][0]["ok"])
        self.assertFalse(data["results"][1]["ok"])
        self.assertEqual(data["results"][1]["transport"], "stdio")
        self.assertEqual(data["results"][1]["tools_count"], 0)
        self.assertEqual(data["results"][1]["tools"], [])
        self.assertIn("simulated saved probe failure", data["results"][1]["error"])
        self.assertTrue(data["results"][2]["ok"])
        self.assertTrue(data["results"][3]["ok"])

        # 2. Negative control: PermissionError during upfront vault validation -> HTTP 403 before any probe runs
        probe_called = False

        def fail_if_probed(*args, **kwargs):
            nonlocal probe_called
            probe_called = True
            raise AssertionError("probe should not run after upfront 403")

        def fake_validate(srv_cfg, **kwargs):
            if srv_cfg["name"] == "saved-2":
                raise PermissionError("vault scope denied upfront")

        with (
            mock.patch.object(
                self.bs._mcp_hub,
                "validate_server_vault_scopes",
                side_effect=fake_validate,
            ),
            mock.patch.object(
                self.bs._mcp_hub,
                "probe_server_configs",
                side_effect=fail_if_probed,
            ),
        ):
            st_val_403, body_val_403 = self._req(
                "POST", "/api/mcp/probe", {"confirm": True}
            )
        self.assertEqual(st_val_403, 403)
        self.assertFalse(body_val_403["success"])
        self.assertIn("vault scope denied upfront", body_val_403["error"])
        self.assertFalse(probe_called)

        # 3. Negative control: PermissionError during probe_server_config -> HTTP 403
        def fake_probe_perm(cfg, **kwargs):
            if cfg["name"] == "saved-2":
                raise PermissionError("vault scope denied during saved probe")
            time.sleep(0.05)
            return {
                "name": cfg["name"],
                "transport": cfg.get("transport", "stdio"),
                "ok": True,
                "tools_count": 0,
                "tools": [],
            }

        with mock.patch.object(
            self.bs._mcp_hub, "probe_server_config", side_effect=fake_probe_perm
        ):
            st_probe_403, body_probe_403 = self._req(
                "POST", "/api/mcp/probe", {"confirm": True}
            )
        self.assertEqual(st_probe_403, 403)
        self.assertFalse(body_probe_403["success"])
        self.assertIn("vault scope denied during saved probe", body_probe_403["error"])

        # 4. Single-server name filtering (including unknown server -> 404)
        probed_names: list[str] = []

        def fake_single_probe(cfg, **kwargs):
            probed_names.append(cfg["name"])
            return {
                "name": cfg["name"],
                "transport": cfg.get("transport", "stdio"),
                "ok": True,
                "tools_count": 2,
                "tools": [],
            }

        with mock.patch.object(
            self.bs._mcp_hub, "probe_server_config", side_effect=fake_single_probe
        ):
            st_single, data_single = self._req(
                "POST", "/api/mcp/probe", {"confirm": True, "name": "saved-2"}
            )
            st_missing, data_missing = self._req(
                "POST", "/api/mcp/probe", {"confirm": True, "name": "no-such-server"}
            )
        self.assertEqual(st_single, 200)
        self.assertTrue(data_single["success"])
        self.assertEqual(data_single["probed_count"], 1)
        self.assertEqual(probed_names, ["saved-2"])
        self.assertEqual([r["name"] for r in data_single["results"]], ["saved-2"])
        self.assertEqual(st_missing, 404)
        self.assertFalse(data_missing["success"])
        self.assertIn("Unknown MCP server", data_missing["error"])

        # 5. Empty saved-server list -> skips probe_server_configs and returns 0 results
        self._cfg_path.write_text(json.dumps([]), encoding="utf-8")
        with mock.patch.object(
            self.bs._mcp_hub,
            "probe_server_configs",
            side_effect=AssertionError("probe_server_configs must not be called"),
        ):
            st_empty, data_empty = self._req(
                "POST", "/api/mcp/probe", {"confirm": True}
            )
        self.assertEqual(st_empty, 200)
        self.assertTrue(data_empty["success"])
        self.assertEqual(data_empty["probed_count"], 0)
        self.assertEqual(data_empty["results"], [])


if __name__ == "__main__":
    unittest.main()
