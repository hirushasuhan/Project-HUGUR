"""Tests for centralized desktop/bridge/state.py shared state store and AST guardrail.

Covers all six cross-module state paths previously broken by by-value symbol
copying in ``_bind_shared_symbols``, ``desktop.bridge_server`` compatibility
facade forwarding, ``BridgeState.reset()``, and an automated AST guardrail
rejecting ``global`` statements across ``desktop/bridge/``.
"""

from __future__ import annotations

import ast
import io
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from desktop import bridge_server  # isort: skip
from desktop import bridge
from desktop.bridge import (
    chat_pipeline,
    events,
    handler,
    models_service,
    server,
    system_service,
    updater,
)
from desktop.bridge.router import RouteContext
from desktop.bridge.routes import models as models_routes
from desktop.bridge.routes import system as system_routes
from desktop.bridge.state import LEGACY_STATE_ATTR_MAP, bridge_state

REPO_ROOT = Path(__file__).resolve().parent.parent
BRIDGE_PKG_DIR = REPO_ROOT / "desktop" / "bridge"


def _find_global_statements_in_source(
    source: str, filename: str = "<mem>"
) -> list[tuple[str, int, list[str]]]:
    """Return list of (filename, lineno, names) for any ast.Global statement in source."""
    tree = ast.parse(source, filename=filename)
    hits: list[tuple[str, int, list[str]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Global):
            hits.append((filename, node.lineno, list(node.names)))
    return hits


class _FakeRouteHandler:
    """Minimal handler stub capturing _send_json responses for direct route tests."""

    def __init__(self) -> None:
        self.responses: list[tuple[int, Any]] = []

    def _send_json(self, payload: Any, status: int = 200) -> None:
        self.responses.append((status, payload))


class TestBridgeSharedState(unittest.TestCase):
    """Verify all six cross-module state paths read live values from bridge_state."""

    def setUp(self) -> None:
        bridge_state.reset()

    def tearDown(self) -> None:
        bridge_state.reset()

    def test_1_pc_control_toggle_visible_in_chat_pipeline(self) -> None:
        """POST /api/desktop/control updates bridge_state.desktop_control_enabled seen by chat_pipeline."""
        fake_handler = _FakeRouteHandler()
        ctx_enable = RouteContext(
            method="POST",
            path="/api/desktop/control",
            query_params={},
            body={"enabled": True, "confirm": True},
        )
        system_routes._post_route_149(fake_handler, ctx_enable)
        self.assertEqual(fake_handler.responses[-1][0], 200)
        self.assertTrue(fake_handler.responses[-1][1]["control_enabled"])
        self.assertTrue(bridge_state.desktop_control_enabled)
        self.assertTrue(bridge_server._desktop_control_enabled)
        self.assertIs(chat_pipeline.bridge_state, bridge_state)
        self.assertTrue(chat_pipeline.bridge_state.desktop_control_enabled)

        # Negative control: disabling PC Control Mode immediately blocks desktop_control
        ctx_disable = RouteContext(
            method="POST",
            path="/api/desktop/control",
            query_params={},
            body={"enabled": False},
        )
        system_routes._post_route_149(fake_handler, ctx_disable)
        self.assertFalse(bridge_state.desktop_control_enabled)
        self.assertFalse(chat_pipeline.bridge_state.desktop_control_enabled)

        # Exercise chat_pipeline's live check: with PC Control disabled, desktop_control returns requires_pc_control
        stub = mock.MagicMock(spec=bridge_server.PAIBridgeHandler)
        with (
            mock.patch.object(
                bridge_server,
                "parse_automation_intent",
                return_value={"kind": "desktop_control"},
            ),
            mock.patch.object(
                bridge_server,
                "_build_desktop_model_callbacks",
                return_value=(None, None, "uia", ""),
            ),
        ):
            res_disabled = (
                chat_pipeline._ChatPipelineHandlerMixin._execute_chat_pipeline_sync(
                    stub,
                    {"prompt": "click the start button", "model": "llama3.2:3b"},
                )
            )
        self.assertTrue(res_disabled.get("requires_pc_control"))

        # Now enable via POST /api/desktop/control and verify chat_pipeline immediately permits it
        system_routes._post_route_149(fake_handler, ctx_enable)
        fake_orch_res = mock.MagicMock(
            ok=True,
            summary="Clicked start button",
            steps=[{"step": 1, "action": "click", "ok": True, "reason": "OK"}],
            pending_action=None,
            vision_used=False,
        )
        with (
            mock.patch.object(
                bridge_server,
                "parse_automation_intent",
                return_value={"kind": "desktop_control"},
            ),
            mock.patch.object(
                bridge_server,
                "_build_desktop_model_callbacks",
                return_value=(None, None, "uia", ""),
            ),
            mock.patch.object(bridge_server, "DesktopController"),
            mock.patch.object(bridge_server, "DesktopOrchestrator") as mock_orch_cls,
        ):
            mock_orch_cls.return_value.run_goal.return_value = fake_orch_res
            res_enabled = (
                chat_pipeline._ChatPipelineHandlerMixin._execute_chat_pipeline_sync(
                    stub,
                    {"prompt": "click the start button", "model": "llama3.2:3b"},
                )
            )
        self.assertFalse(res_enabled.get("requires_pc_control", False))
        self.assertTrue(res_enabled.get("success"))
        mock_orch_cls.return_value.run_goal.assert_called_once()

    def test_2_team_latest_run_id_visible_in_handler(self) -> None:
        """_store_team_run_snapshot updates team_latest_run_id read by handler.py."""
        run_id = "team-run-live-123"
        orig_runs = dict(bridge_server._TEAM_RUNS)
        try:
            system_service._store_team_run_snapshot(
                run_id, {"status": "RUNNING", "active_role": "architect"}
            )
            self.assertEqual(bridge_state.team_latest_run_id, run_id)
            self.assertEqual(bridge_server._TEAM_LATEST_RUN_ID, run_id)

            # Verify handler._build_team_status_payload resolves latest run without explicit run_id
            h = handler.PAIBridgeHandler.__new__(handler.PAIBridgeHandler)
            snap = h._build_team_status_payload()
            self.assertEqual(snap.get("run_id"), run_id)
            self.assertEqual(snap.get("active_role"), "architect")
        finally:
            with bridge_state.team_runs_lock:
                bridge_server._TEAM_RUNS.clear()
                bridge_server._TEAM_RUNS.update(orig_runs)

    def test_3_ollama_diagnostics_visible_in_routes_and_handler(self) -> None:
        """Ollama status message and switch result updated in models_service are visible in routes/models.py and handler.py."""
        fake_switch = {
            "ok": False,
            "requires_remediation": True,
            "remediation": "Run systemctl restart ollama to apply custom path.",
        }
        fake_mgr = mock.MagicMock()
        fake_mgr.switch_model_storage.return_value = fake_switch

        with tempfile.TemporaryDirectory() as tmpdir:
            with (
                mock.patch.object(
                    bridge_server, "probe_ollama_endpoint", return_value=True
                ),
                mock.patch.object(
                    bridge_server, "_get_ollama_service_manager", return_value=fake_mgr
                ),
                mock.patch.object(sys, "platform", "linux"),
            ):
                ok = models_service.ensure_ollama_server(custom_models_path=tmpdir)
            self.assertFalse(ok)
            self.assertEqual(bridge_state.last_ollama_switch_result, fake_switch)
            self.assertEqual(
                bridge_state.last_ollama_status_message,
                fake_switch["remediation"],
            )
            self.assertEqual(
                bridge_server._LAST_OLLAMA_STATUS_MESSAGE,
                fake_switch["remediation"],
            )
            self.assertEqual(
                bridge_server._LAST_OLLAMA_SWITCH_RESULT,
                fake_switch,
            )

            # Verify routes/models.py reads the live diagnostics when handling model storage switch
            fake_handler = _FakeRouteHandler()
            with (
                mock.patch.object(
                    bridge_server, "set_model_storage_path", return_value=True
                ),
                mock.patch.object(
                    bridge_server, "ensure_ollama_server", return_value=False
                ),
                mock.patch.object(
                    bridge_server, "get_model_storage_path", return_value=tmpdir
                ),
                mock.patch.object(
                    bridge_server,
                    "get_disk_free_for_path",
                    return_value={"free_gb": 50},
                ),
            ):
                ctx = RouteContext(
                    method="POST",
                    path="/api/models/storage",
                    query_params={},
                    body={"path": tmpdir},
                )
                models_routes._post_route_108(fake_handler, ctx)

            status_code, payload = fake_handler.responses[-1]
            self.assertEqual(status_code, 200)
            self.assertEqual(payload.get("ollama_warning"), fake_switch["remediation"])
            self.assertEqual(payload.get("ollama_service"), fake_switch)
            self.assertEqual(payload.get("remediation"), fake_switch["remediation"])

            # Verify handler._handle_pull_model emits the live status message via SSE
            h = handler.PAIBridgeHandler.__new__(handler.PAIBridgeHandler)
            h.wfile = io.BytesIO()
            h.send_response = mock.MagicMock()
            h.send_header = mock.MagicMock()
            h._send_cors_headers = mock.MagicMock()
            h.end_headers = mock.MagicMock()
            with (
                mock.patch.object(
                    bridge_server, "ensure_ollama_server", return_value=False
                ),
                mock.patch.object(
                    bridge_server, "get_model_storage_path", return_value=tmpdir
                ),
            ):
                h._handle_pull_model({"model": "llama3.2:3b"})
            sse_out = h.wfile.getvalue().decode("utf-8")
            self.assertIn(fake_switch["remediation"], sse_out)

    def test_4_hardware_cache_invalidation_clears_system_service_cache(self) -> None:
        """_invalidate_deep_hardware_snapshot_cache clears cache read by detect_system_hardware."""
        stale_hw = {
            "os": "StaleOS",
            "cpu": "StaleCPU",
            "cores": 2,
            "threads": 4,
            "gpus": ["StaleGPU"],
            "ram_total_gb": 8.0,
            "ram_avail_gb": 4.0,
            "storage": {
                "drive": "/",
                "total_gb": 100.0,
                "free_gb": 50.0,
                "used_gb": 50.0,
            },
        }
        bridge_state.hardware_cache = stale_hw
        bridge_state.hardware_cache_ts = time.time()

        # Confirm cached data is returned before invalidation
        with (
            mock.patch.object(
                bridge_server.platform_ops, "get_default_storage_root", return_value="/"
            ),
            mock.patch.object(
                bridge_server.hardware_deep_probe,
                "read_memory_commit_info",
                return_value={"avail_phys_mb": 4096},
            ),
        ):
            before = system_service.detect_system_hardware()
        self.assertEqual(before["cpu"], "StaleCPU")

        # Invalidate via models_service and verify system_service recomputes fresh snapshot
        fresh_deep = {
            "os": "FreshOS",
            "cpu": {"name": "FreshCPU", "physical_cores": 8, "logical_cores": 16},
            "memory": {"total_phys_mb": 32768.0, "avail_phys_mb": 24576.0},
            "gpu": {"gpus": [{"name": "FreshGPU", "vram_total_mb": 8192.0}]},
            "storage": {
                "drive": "/",
                "total_gb": 500.0,
                "free_gb": 400.0,
                "used_gb": 100.0,
            },
        }
        models_service._invalidate_deep_hardware_snapshot_cache()
        self.assertIsNone(bridge_state.hardware_cache)
        self.assertEqual(bridge_state.hardware_cache_ts, 0.0)

        with mock.patch.object(
            bridge_server, "_get_shared_deep_hardware_snapshot", return_value=fresh_deep
        ):
            after = system_service.detect_system_hardware()
        self.assertEqual(after["cpu"], "FreshCPU")
        self.assertEqual(after["os"], "FreshOS")
        self.assertEqual(bridge_state.hardware_cache["cpu"], "FreshCPU")

    def test_5_ephemeral_port_visible_to_updater_and_facade(self) -> None:
        """Binding an ephemeral port in server.py updates bridge_state.port seen by updater.py and bridge_server.PORT."""
        fake_server = mock.MagicMock()
        fake_server.server_address = ("127.0.0.1", 54321)
        fake_server.serve_forever.side_effect = KeyboardInterrupt()

        with (
            mock.patch.object(sys, "argv", ["bridge_server.py", "--port", "0"]),
            mock.patch.object(server, "ThreadingHTTPServer", return_value=fake_server),
            mock.patch.object(bridge_server, "init_desktop_privacy_state"),
            mock.patch.object(bridge_server, "migrate_external_gguf_roots_to_indexer"),
            mock.patch.object(bridge_server, "_start_parent_watchdog"),
            mock.patch.object(bridge_server, "_shutdown_runtime_telemetry_resources"),
            mock.patch.object(bridge_server._chat_job_manager, "compact_all_sessions"),
            mock.patch.object(bridge_server._openai_local_server, "auto_start", False),
            mock.patch.object(bridge_server._openai_local_server, "stop"),
            mock.patch.object(server.threading, "Thread"),
        ):
            server.run_bridge_server()

        self.assertEqual(bridge_state.port, 54321)
        self.assertEqual(bridge_server.PORT, 54321)
        self.assertEqual(bridge.PORT, 54321)

        # Verify updater.py reads bridge_state.port when writing pending_update.json
        with tempfile.TemporaryDirectory() as tmpdir:
            pai_dir = Path(tmpdir)
            staged_zip = pai_dir / "HUGUR-v9.9.9.zip"
            staged_zip.write_bytes(b"zip")
            manifest = pai_dir / "manifest.json"
            manifest.write_text("{}", encoding="utf-8")
            sig = pai_dir / "manifest.sig"
            sig.write_text("sig", encoding="utf-8")

            mgr = updater.PAIUpdateManager.__new__(updater.PAIUpdateManager)
            mgr.lock = threading.Lock()
            mgr.download_state = {
                "status": "ready",
                "target_version": "9.9.9",
                "staged_path": str(staged_zip),
                "manifest_path": str(manifest),
                "signature_path": str(sig),
                "expected_sha256": "abc",
                "is_simulated": False,
                "verification_mode": "ed25519",
            }
            mgr._publish_update_event = mock.MagicMock()
            with (
                mock.patch.object(
                    updater, "_resolve_install_root_for_releases", return_value=pai_dir
                ),
                mock.patch.object(updater.subprocess, "Popen"),
            ):
                res = mgr.apply_update()
            self.assertTrue(res.get("success"), res)
            pending = json.loads(
                (pai_dir / "pending_update.json").read_text(encoding="utf-8")
            )
            self.assertEqual(pending["bridge_port"], 54321)

    def test_6_sse_client_counters_shared_across_handler_chat_pipeline_events_and_facade(
        self,
    ) -> None:
        """Mutating SSE counters in handler/chat_pipeline is immediately reflected on bridge_server and events."""
        self.assertEqual(bridge_server._ACTIVE_RUNTIME_SSE_CLIENTS, 0)
        self.assertEqual(bridge_server._ACTIVE_CHAT_SSE_CLIENTS, 0)
        self.assertEqual(bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS, 0)
        self.assertIs(events._RUNTIME_SSE_LOCK, bridge_state.runtime_sse_lock)
        self.assertIs(events._CHAT_SSE_LOCK, bridge_state.chat_sse_lock)
        self.assertIs(events._HUB_QUEUE_SSE_LOCK, bridge_state.hub_queue_sse_lock)

        # Runtime SSE counter in handler.py
        h = handler.PAIBridgeHandler.__new__(handler.PAIBridgeHandler)
        h.send_response = mock.MagicMock(side_effect=BrokenPipeError("disconnect"))
        h.send_header = mock.MagicMock()
        h._send_cors_headers = mock.MagicMock()
        h.end_headers = mock.MagicMock()
        observed_runtime: list[int] = []

        def _capture_runtime_send(_code: int) -> None:
            observed_runtime.append(bridge_server._ACTIVE_RUNTIME_SSE_CLIENTS)
            observed_runtime.append(events.bridge_state.active_runtime_sse_clients)
            raise BrokenPipeError("disconnect")

        h.send_response = _capture_runtime_send
        h._handle_runtime_stream()
        self.assertEqual(observed_runtime, [1, 1])
        self.assertEqual(bridge_server._ACTIVE_RUNTIME_SSE_CLIENTS, 0)
        self.assertEqual(events.bridge_state.active_runtime_sse_clients, 0)

        # Chat SSE counter in chat_pipeline.py
        observed_chat: list[int] = []
        task_id = "task-sse-counter-test"
        with bridge_server._chat_job_manager.lock:
            bridge_server._chat_job_manager.jobs[task_id] = {
                "status": "done",
                "events": [],
            }
        try:

            def _capture_chat_send(_code: int) -> None:
                observed_chat.append(bridge_server._ACTIVE_CHAT_SSE_CLIENTS)
                observed_chat.append(events.bridge_state.active_chat_sse_clients)
                raise BrokenPipeError("disconnect")

            h.send_response = _capture_chat_send
            h._handle_chat_stream(task_id)
            self.assertEqual(observed_chat, [1, 1])
            self.assertEqual(bridge_server._ACTIVE_CHAT_SSE_CLIENTS, 0)
            self.assertEqual(events.bridge_state.active_chat_sse_clients, 0)
        finally:
            with bridge_server._chat_job_manager.lock:
                bridge_server._chat_job_manager.jobs.pop(task_id, None)

        # Hub queue SSE counter in handler.py
        observed_hub: list[int] = []

        def _capture_hub_subscribe() -> None:
            observed_hub.append(bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS)
            observed_hub.append(events.bridge_state.active_hub_queue_sse_clients)
            return None

        h._send_json = mock.MagicMock()
        with mock.patch.object(
            bridge_server._hub_download_mgr,
            "subscribe",
            side_effect=_capture_hub_subscribe,
        ):
            h._handle_hub_queue_stream()
        self.assertEqual(observed_hub, [1, 1])
        self.assertEqual(bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS, 0)


class TestBridgeStateFacadeAndGuardrails(unittest.TestCase):
    """Verify BridgeState.reset(), facade forwarding, bytecode invariant, and AST guardrail."""

    def tearDown(self) -> None:
        bridge_state.reset()

    def test_facade_forwards_read_write_delete_and_patch_for_all_34_legacy_names(
        self,
    ) -> None:
        self.assertEqual(len(LEGACY_STATE_ATTR_MAP), 34)
        for legacy_name, field_name in LEGACY_STATE_ATTR_MAP.items():
            with self.subTest(legacy_name=legacy_name):
                default_val = getattr(bridge_state, field_name)
                self.assertEqual(getattr(bridge_server, legacy_name), default_val)

                sentinel = f"sentinel-{field_name}"
                setattr(bridge_server, legacy_name, sentinel)
                self.assertEqual(getattr(bridge_state, field_name), sentinel)
                self.assertEqual(getattr(bridge_server, legacy_name), sentinel)
                self.assertEqual(getattr(bridge, legacy_name), sentinel)

                # mock.patch.object must restore the previous value cleanly
                with mock.patch.object(bridge_server, legacy_name, "patched"):
                    self.assertEqual(getattr(bridge_state, field_name), "patched")
                self.assertEqual(getattr(bridge_state, field_name), sentinel)

                # delattr resets field to default without breaking subsequent reads
                delattr(bridge_server, legacy_name)
                self.assertEqual(getattr(bridge_state, field_name), default_val)
                self.assertEqual(getattr(bridge_server, legacy_name), default_val)

    def test_bridge_state_reset_restores_defaults_and_preserves_locks(self) -> None:
        orig_locks = (
            bridge_state.hardware_cache_lock,
            bridge_state.team_runs_lock,
            bridge_state.runtime_sse_lock,
            bridge_state.chat_sse_lock,
            bridge_state.hub_queue_sse_lock,
        )
        bridge_state.port = 12345
        bridge_state.desktop_control_enabled = True
        bridge_state.team_latest_run_id = "run-xyz"
        bridge_state.last_ollama_status_message = "err"
        bridge_state.hardware_cache = {"cpu": "mock"}
        bridge_state.active_runtime_sse_clients = 3

        bridge_state.reset()

        self.assertFalse(bridge_state.desktop_control_enabled)
        self.assertEqual(bridge_state.team_latest_run_id, "")
        self.assertEqual(bridge_state.last_ollama_status_message, "")
        self.assertIsNone(bridge_state.hardware_cache)
        self.assertEqual(bridge_state.active_runtime_sse_clients, 0)
        self.assertEqual(
            orig_locks,
            (
                bridge_state.hardware_cache_lock,
                bridge_state.team_runs_lock,
                bridge_state.runtime_sse_lock,
                bridge_state.chat_sse_lock,
                bridge_state.hub_queue_sse_lock,
            ),
        )

    def test_bind_shared_symbols_shares_single_bridge_state_without_mutable_scalars(
        self,
    ) -> None:
        for mod in bridge.ALL_BRIDGE_MODULES:
            self.assertIs(mod.__dict__.get("bridge_state"), bridge_state)
            for legacy_name in LEGACY_STATE_ATTR_MAP:
                self.assertNotIn(
                    legacy_name,
                    mod.__dict__,
                    f"Mutable state scalar {legacy_name} must not be copied into {mod.__name__}",
                )

    def test_state_module_preserves_dont_write_bytecode_invariant(self) -> None:
        self.assertTrue(sys.dont_write_bytecode)
        src = (BRIDGE_PKG_DIR / "state.py").read_text(encoding="utf-8")
        self.assertIn("sys.dont_write_bytecode = True", src)
        pyc_files = list(BRIDGE_PKG_DIR.rglob("*.pyc"))
        self.assertEqual(
            pyc_files, [], f"Unexpected .pyc files under desktop/bridge/: {pyc_files}"
        )

    def test_ast_guardrail_no_global_statements_in_desktop_bridge(self) -> None:
        """Fail if any module under desktop/bridge/ introduces a global statement."""
        violations: list[tuple[str, int, list[str]]] = []
        for py_file in sorted(BRIDGE_PKG_DIR.rglob("*.py")):
            rel = str(py_file.relative_to(REPO_ROOT))
            violations.extend(
                _find_global_statements_in_source(
                    py_file.read_text(encoding="utf-8"), filename=rel
                )
            )
        self.assertEqual(
            violations,
            [],
            f"Found forbidden `global` statements in desktop/bridge/: {violations}",
        )

    def test_ast_guardrail_negative_control_detects_global_statement(self) -> None:
        """Negative control: AST guardrail must detect a synthetic `global` statement."""
        bad_code = "def mutate():\n    global _desktop_control_enabled\n    _desktop_control_enabled = True\n"
        hits = _find_global_statements_in_source(bad_code, filename="synthetic.py")
        self.assertEqual(hits, [("synthetic.py", 2, ["_desktop_control_enabled"])])


if __name__ == "__main__":
    unittest.main()
