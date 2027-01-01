"""Signed plugin registration, hook approval and live fixture MCP tests."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

try:
    import _bootstrap  # noqa: F401
except ImportError:
    from . import _bootstrap  # noqa: F401

from research import ephemeral_policy, nvidia_signatures, plugin_runtime
from research.capabilities import PermissionDenied
from research.mcp_hub import MCPHubManager, MCPVaultManager
from research.plugin_manager import PluginBundleManager


class PluginRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name) / "project"
        self.project.mkdir()
        self.source = Path(self.temp.name) / "plugin"
        (self.source / ".codex-plugin").mkdir(parents=True)
        (self.source / "scripts").mkdir()
        (self.source / "skills/demo").mkdir(parents=True)
        (self.source / "plugin.oms.sig").write_text("test signature")
        (self.source / "skills/demo/SKILL.md").write_text(
            "---\nname: demo\ndescription: Inspect deployment evidence\n---\nRead deployment documentation."
        )
        self.hook = self.source / "scripts/hook.py"
        self.hook.write_text(
            'import json,sys\npayload=json.load(sys.stdin)\nprint(json.dumps({"received":payload.get("value")}))\n'
        )
        self.manifest = {
            "name": "nvidia-fixture",
            "skills": ["./skills"],
            "hooks": {
                "hooks": {
                    "UserPromptSubmit": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": 'python "${PLUGIN_ROOT}/scripts/hook.py"',
                                    "timeout": 5,
                                }
                            ]
                        }
                    ]
                }
            },
            "mcpServers": {
                "fixture": {
                    "command": sys.executable,
                    "args": ["${PLUGIN_ROOT}/scripts/server.py"],
                }
            },
        }
        self.write_manifest()
        (self.source / "scripts/server.py").write_text(
            "import json,sys\nfor line in sys.stdin:\n"
            " request=json.loads(line)\n"
            ' if "id" not in request: continue\n'
            ' method=request.get("method")\n'
            ' result={"tools":[],"resources":[],"prompts":[]}\n'
            ' if method=="initialize": result={"protocolVersion":"2024-11-05","capabilities":{},"serverInfo":{"name":"fixture","version":"1"}}\n'
            ' print(json.dumps({"jsonrpc":"2.0","id":request["id"],"result":result}),flush=True)\n'
        )
        self.verifier = patch.object(
            plugin_runtime,
            "verify_nvidia_bundle",
            return_value={"status": "verified", "fixture": True},
        )
        self.verifier.start()
        self.addCleanup(self.verifier.stop)

    def write_manifest(self):
        (self.source / ".codex-plugin/plugin.json").write_text(
            json.dumps(self.manifest)
        )

    def register(self):
        preview = plugin_runtime.preview_registration(str(self.source))
        active = plugin_runtime.register_plugin(
            str(self.project), preview, preview["digest"]
        )
        return preview, active

    def test_registration_discovers_skills_and_roundtrips_binary_assets(self):
        (self.source / "logo.bin").write_bytes(bytes(range(256)))
        preview, active = self.register()
        root, _ = plugin_runtime.load_registered_plugin(self.project, active["name"])
        self.assertEqual((root / "logo.bin").read_bytes(), bytes(range(256)))
        manager = PluginBundleManager(
            self.project / "legacy.json", self.project / "legacy"
        )
        skills = manager.load_workspace_skills(self.project)
        self.assertEqual(skills[0]["slug"], "nvidia-fixture-demo")
        servers = plugin_runtime.registered_mcp_servers(
            str(self.project), active["name"]
        )
        self.assertEqual(servers[0]["plugin_digest"], preview["digest"])
        self.assertTrue(servers[0]["read_only"])

    def test_hook_requires_confirmation_and_binds_digest(self):
        preview, active = self.register()
        args = (
            str(self.project),
            active["name"],
            "UserPromptSubmit",
            {"value": "hello"},
        )
        with self.assertRaises(PermissionDenied):
            plugin_runtime.run_plugin_hooks(*args, approved_digest=preview["digest"])
        with self.assertRaises(ValueError):
            plugin_runtime.run_plugin_hooks(
                *args, approved_digest="0" * 64, confirm_fn=lambda _: True
            )
        result = plugin_runtime.run_plugin_hooks(
            *args, approved_digest=preview["digest"], confirm_fn=lambda _: True
        )
        self.assertEqual(result["results"], [{"received": "hello"}])

    def test_registered_files_and_signature_revalidated_before_execution(self):
        preview, active = self.register()
        root, _ = plugin_runtime.load_registered_plugin(self.project, active["name"])
        (root / "scripts/hook.py").write_text("modified")
        with self.assertRaises(ValueError):
            plugin_runtime.run_plugin_hooks(
                str(self.project),
                active["name"],
                "UserPromptSubmit",
                {},
                approved_digest=preview["digest"],
                confirm_fn=lambda _: True,
            )

    def test_signature_failure_prevents_publication(self):
        preview = plugin_runtime.preview_registration(str(self.source))
        with patch.object(
            plugin_runtime,
            "verify_nvidia_bundle",
            side_effect=ValueError("invalid signature"),
        ):
            with self.assertRaises(ValueError):
                plugin_runtime.register_plugin(
                    str(self.project), preview, preview["digest"]
                )
        self.assertFalse(
            (self.project / ".hugur/plugins/nvidia-fixture/active.json").exists()
        )

    def test_mcp_connection_uses_existing_transport_and_explicit_approval(self):
        preview, active = self.register()
        hub = MCPHubManager(
            config_path=self.project / "mcp.json",
            vault=MCPVaultManager(self.project / "vault.json"),
        )
        with self.assertRaises(ValueError):
            plugin_runtime.connect_plugin_mcp(
                str(self.project),
                active["name"],
                hub,
                None,
                approved_digest=preview["digest"],
            )
        try:
            connected = plugin_runtime.connect_plugin_mcp(
                str(self.project),
                active["name"],
                hub,
                lambda _: True,
                approved_digest=preview["digest"],
            )
            self.assertTrue(connected[0]["connected"])
            self.assertTrue(connected[0]["read_only"])
        finally:
            for name in hub.get_live_clients():
                hub.disconnect_server(name)

    def test_mcp_rejects_version_mismatch_and_remote_servers(self):
        preview, active = self.register()
        hub = MagicMock()
        with self.assertRaises(ValueError):
            plugin_runtime.connect_plugin_mcp(
                str(self.project),
                active["name"],
                hub,
                lambda _: True,
                approved_digest="0" * 64,
            )
        hub.connect_server_config.assert_not_called()
        self.manifest["mcpServers"] = {"remote": {"url": "https://example.com/mcp"}}
        self.write_manifest()
        with self.assertRaises(ValueError):
            plugin_runtime.preview_registration(str(self.source))

    def test_updates_compare_expected_version_and_ephemeral_registration_is_denied(
        self,
    ):
        preview, _ = self.register()
        with self.assertRaises(ValueError):
            plugin_runtime.register_plugin(
                str(self.project), preview, preview["digest"]
            )
        with ephemeral_policy.ephemeral_context(True, "ephemeral-plugin"):
            with self.assertRaises(ValueError):
                plugin_runtime.register_plugin(
                    str(self.project), preview, preview["digest"], preview["digest"]
                )

    def test_shell_injection_and_traversal_are_rejected(self):
        self.manifest["hooks"]["hooks"]["UserPromptSubmit"][0]["hooks"][0][
            "command"
        ] = "python -c print(1)"
        self.write_manifest()
        preview, active = self.register()
        with self.assertRaises(ValueError):
            plugin_runtime.run_plugin_hooks(
                str(self.project),
                active["name"],
                "UserPromptSubmit",
                {},
                approved_digest=preview["digest"],
                confirm_fn=lambda _: True,
            )
        with patch.object(
            plugin_runtime.ingest,
            "_is_symlink_or_reparse",
            side_effect=lambda p: Path(p).name == "scripts",
        ):
            with self.assertRaises(ValueError):
                plugin_runtime.preview_registration(str(self.source))

    def test_signature_adapter_uses_pinned_anchor_and_fails_closed(self):
        with patch.object(
            nvidia_signatures.subprocess,
            "run",
            return_value=SimpleNamespace(returncode=0),
        ) as run:
            receipt = nvidia_signatures.verify_nvidia_bundle(self.source, "plugin")
            self.assertEqual(
                receipt["trust_anchor_sha256"], nvidia_signatures.NVIDIA_ROOT_SHA256
            )
            self.assertNotIn("--ignore_unsigned_files", run.call_args.args[0])
            self.assertIn("-I", run.call_args.args[0])
        with patch.object(
            nvidia_signatures.subprocess,
            "run",
            return_value=SimpleNamespace(returncode=1),
        ):
            with self.assertRaises(ValueError):
                nvidia_signatures.verify_nvidia_bundle(self.source, "plugin")

    def test_signature_staging_excludes_only_child_signature_metadata(self):
        (self.source / "skills/demo/skill.oms.sig").write_text(
            "detached signature metadata"
        )
        (self.source / "unexpected.py").write_text("print('unexpected')")

        def verifier(command, **kwargs):
            directory = Path(command[command.index("certificate") + 1])
            self.assertFalse((directory / "skills/demo/skill.oms.sig").exists())
            self.assertTrue((directory / "unexpected.py").exists())
            self.assertEqual(
                Path(command[command.index("--signature") + 1]).parent, directory
            )
            return SimpleNamespace(returncode=1)

        with patch.object(nvidia_signatures.subprocess, "run", side_effect=verifier):
            with self.assertRaises(ValueError):
                nvidia_signatures.verify_nvidia_bundle(self.source, "plugin")

    def test_runtime_endpoint_requires_project_and_execution_confirmation(self):
        from desktop.bridge import auth
        from desktop.bridge.routes import agents

        policy = auth.get_bridge_route_workspace_policy("POST", "/api/plugins/runtime")
        self.assertIn("project_path", policy.required_param_names)
        handler = SimpleNamespace(
            _resolve_workspace_or_send_error=MagicMock(return_value=self.project),
            _send_json=MagicMock(),
        )
        context = SimpleNamespace(
            body={
                "project_path": str(self.project),
                "plugin": "nvidia-fixture",
                "action": "hook",
            }
        )
        with patch.object(agents, "_is_ephemeral_request", return_value=False):
            agents._post_plugin_runtime(handler, context)
        self.assertEqual(handler._send_json.call_args.kwargs["status"], 403)
        handler._resolve_workspace_or_send_error.return_value = None
        handler._send_json.reset_mock()
        agents._post_plugin_runtime(handler, context)
        handler._send_json.assert_not_called()

    def test_runtime_endpoint_connect_uses_live_hub_and_rejects_stale_approval(self):
        from desktop.bridge.routes import agents

        preview, active = self.register()
        handler = SimpleNamespace(
            _resolve_workspace_or_send_error=MagicMock(return_value=self.project),
            _send_json=MagicMock(),
        )
        body = {
            "project_path": str(self.project),
            "plugin": active["name"],
            "action": "connect",
            "confirm": True,
            "approved_digest": preview["digest"],
        }
        hub = MagicMock()
        with (
            patch.object(agents, "_is_ephemeral_request", return_value=False),
            patch.object(agents, "_mcp_hub", hub),
            patch.object(
                plugin_runtime, "connect_plugin_mcp", return_value=["demo"]
            ) as connect,
        ):
            agents._post_plugin_runtime(handler, SimpleNamespace(body=body))
            self.assertIs(connect.call_args.args[2], hub)
            self.assertTrue(handler._send_json.call_args.args[0]["success"])
            connect.reset_mock()
            body["approved_digest"] = "0" * 64
            agents._post_plugin_runtime(handler, SimpleNamespace(body=body))
            connect.assert_not_called()
            self.assertEqual(handler._send_json.call_args.kwargs["status"], 400)

    def test_hook_timeout_output_budget_and_ephemeral_execution(self):
        preview, active = self.register()
        args = (str(self.project), active["name"], "UserPromptSubmit", {})
        with patch.object(
            plugin_runtime.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired("hook", 1),
        ):
            with self.assertRaisesRegex(ValueError, "timed out"):
                plugin_runtime.run_plugin_hooks(
                    *args, approved_digest=preview["digest"], confirm_fn=lambda _: True
                )
        with patch.object(
            plugin_runtime.subprocess,
            "run",
            return_value=SimpleNamespace(
                returncode=0, stdout=b"x" * (1024 * 1024 + 1), stderr=b""
            ),
        ):
            with self.assertRaisesRegex(ValueError, "output exceeds"):
                plugin_runtime.run_plugin_hooks(
                    *args, approved_digest=preview["digest"], confirm_fn=lambda _: True
                )
        with ephemeral_policy.ephemeral_context(True, "ephemeral-hook"):
            with self.assertRaises(ValueError):
                plugin_runtime.run_plugin_hooks(
                    *args, approved_digest=preview["digest"], confirm_fn=lambda _: True
                )

    def test_mcp_failure_disconnects_only_new_connections(self):
        preview, active = self.register()
        configs = [
            {"name": "one", "plugin_digest": preview["digest"]},
            {"name": "two", "plugin_digest": preview["digest"]},
        ]
        hub = MagicMock()
        hub.get_live_clients.return_value = {}
        hub.connect_server_config.side_effect = [
            {"name": "one"},
            RuntimeError("second failed"),
        ]
        with patch.object(
            plugin_runtime, "registered_mcp_servers", return_value=configs
        ):
            with self.assertRaises(RuntimeError):
                plugin_runtime.connect_plugin_mcp(
                    str(self.project),
                    active["name"],
                    hub,
                    lambda _: True,
                    approved_digest=preview["digest"],
                )
        hub.disconnect_server.assert_called_once_with("one")

    def test_snapshot_credentials_and_resource_limits_are_rejected(self):
        (self.source / "config.json").write_text("ghp_" + "X" * 36)
        with self.assertRaises(ValueError):
            plugin_runtime.preview_registration(str(self.source))
        (self.source / "config.json").unlink()
        with patch.object(plugin_runtime, "MAX_PLUGIN_BYTES", 16):
            with self.assertRaises(ValueError):
                plugin_runtime.preview_registration(str(self.source))
        with patch.object(plugin_runtime, "MAX_PLUGIN_ENTRIES", 1):
            with self.assertRaises(ValueError):
                plugin_runtime.preview_registration(str(self.source))

    def test_vault_references_survive_registration_and_raw_keys_are_rejected(self):
        self.manifest["mcpServers"]["fixture"]["env"] = {
            "NVIDIA_API_KEY": "${VAULT:nvidia-key}"
        }
        self.write_manifest()
        _, active = self.register()
        configs = plugin_runtime.registered_mcp_servers(
            str(self.project), active["name"]
        )
        self.assertEqual(configs[0]["env"]["NVIDIA_API_KEY"], "${VAULT:nvidia-key}")
        self.manifest["mcpServers"]["fixture"]["env"] = {
            "NVIDIA_API_KEY": "plaintext-credential"
        }
        self.write_manifest()
        with self.assertRaises(ValueError):
            plugin_runtime.preview_registration(str(self.source))

    def test_modified_trust_anchor_is_rejected(self):
        with patch.object(nvidia_signatures, "NVIDIA_ROOT_SHA256", "0" * 64):
            with self.assertRaises(ValueError):
                nvidia_signatures.verify_nvidia_bundle(self.source, "plugin")
