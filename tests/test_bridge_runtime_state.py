"""Regression tests for BridgeRuntimeState, explicit imports, and bridge_server facade."""

from __future__ import annotations

import pathlib
import re
import subprocess
import sys
import unittest
from typing import Any
from unittest.mock import patch

import pytest

from desktop import bridge as bridge_pkg
from desktop import bridge_server
from desktop.bridge import (
    chat_jobs,
    chat_pipeline,
    handler,
    models_service,
    server,
    state,
    system_service,
    updater,
)
from desktop.bridge.router import RouteContext
from desktop.bridge.routes import models as routes_models
from desktop.bridge.routes import static as routes_static
from desktop.bridge.routes import system as routes_system

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
BRIDGE_DIR = REPO_ROOT / "desktop" / "bridge"
PYPROJECT_PATH = REPO_ROOT / "pyproject.toml"


class TestNoNamespaceFloodingAndStaticGuards(unittest.TestCase):
    """Verify namespace flooding and F821/mypy overrides are removed."""

    def test_bridge_init_does_not_flood_module_dicts(self) -> None:
        self.assertFalse(hasattr(bridge_pkg, "_bind_shared_symbols"))
        self.assertFalse(hasattr(bridge_pkg, "_EXPORTED_SYMBOLS"))
        # routes/static.py does not import ChatJobManager or ensure_ollama_server;
        # without namespace flooding those symbols must not appear in its __dict__.
        self.assertNotIn("ChatJobManager", routes_static.__dict__)
        self.assertNotIn("ensure_ollama_server", routes_static.__dict__)
        self.assertNotIn("_TEAM_RUNS", routes_static.__dict__)

    def test_no_file_wide_f821_suppression_in_bridge_package(self) -> None:
        f821_re = re.compile(r"#\s*ruff:\s*noqa\b[^\n]*\bF821\b")
        offenders: list[str] = []
        for py_file in sorted(BRIDGE_DIR.rglob("*.py")):
            text = py_file.read_text(encoding="utf-8")
            if f821_re.search(text):
                offenders.append(py_file.relative_to(REPO_ROOT).as_posix())
        self.assertEqual(offenders, [], f"Unexpected F821 suppressions: {offenders}")

    def test_pyproject_does_not_disable_name_defined_for_bridge(self) -> None:
        text = PYPROJECT_PATH.read_text(encoding="utf-8")
        self.assertNotIn('module = ["desktop.bridge.*"]', text)
        self.assertNotIn('disable_error_code = ["name-defined"]', text)

    def test_every_bridge_module_disables_bytecode_writing(self) -> None:
        missing: list[str] = []
        for py_file in [
            REPO_ROOT / "desktop" / "bridge_server.py",
            *sorted(BRIDGE_DIR.rglob("*.py")),
        ]:
            text = py_file.read_text(encoding="utf-8")
            if "sys.dont_write_bytecode = True" not in text:
                missing.append(py_file.relative_to(REPO_ROOT).as_posix())
        self.assertEqual(missing, [], f"Missing dont_write_bytecode: {missing}")

    def test_standalone_release_slot_import_works(self) -> None:
        """Verify bridge_server.py can be imported as a top-level script in a release slot."""
        desktop_dir = str(REPO_ROOT / "desktop")
        code = (
            "import sys; "
            f"sys.path.insert(0, {desktop_dir!r}); "
            "import bridge_server; "
            "assert bridge_server.HOST == '127.0.0.1'; "
            "assert isinstance(bridge_server.PORT, int); "
            "assert sys.dont_write_bytecode is True"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(REPO_ROOT / "desktop"),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Standalone import failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )


class TestBridgeRuntimeStateSync(unittest.TestCase):
    """Verify all migrated runtime state fields stay synchronized across modules."""

    def setUp(self) -> None:
        rt = state.runtime_state
        self._orig_state = {
            "desktop_control_enabled": rt.desktop_control_enabled,
            "last_ollama_status_message": rt.last_ollama_status_message,
            "last_ollama_switch_result": rt.last_ollama_switch_result,
            "team_latest_run_id": rt.team_latest_run_id,
            "supervisor_latest_run_id": rt.supervisor_latest_run_id,
            "port": rt.port,
            "active_chat_sse_clients": rt.active_chat_sse_clients,
            "active_runtime_sse_clients": rt.active_runtime_sse_clients,
            "active_hub_queue_sse_clients": rt.active_hub_queue_sse_clients,
            "hardware_cache": rt.hardware_cache,
            "hardware_cache_ts": rt.hardware_cache_ts,
        }

    def tearDown(self) -> None:
        rt = state.runtime_state
        for key, val in self._orig_state.items():
            setattr(rt, key, val)

    def test_desktop_control_enabled_syncs_between_system_route_and_chat_pipeline(
        self,
    ) -> None:
        sent: list[tuple[dict[str, Any], int]] = []

        class _FakeHandler:
            def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
                sent.append((payload, status))

        ctx_enable = RouteContext(
            method="POST",
            path="/api/desktop_control/toggle",
            query_params={},
            body={"enabled": True, "confirm": True},
        )
        routes_system._post_route_149(_FakeHandler(), ctx_enable)
        self.assertEqual(sent[-1], ({"success": True, "control_enabled": True}, 200))
        self.assertTrue(chat_pipeline.runtime_state.desktop_control_enabled)
        self.assertTrue(bridge_server._desktop_control_enabled)
        self.assertTrue(bridge_pkg._desktop_control_enabled)

        ctx_disable = RouteContext(
            method="POST",
            path="/api/desktop_control/toggle",
            query_params={},
            body={"enabled": False},
        )
        routes_system._post_route_149(_FakeHandler(), ctx_disable)
        self.assertFalse(chat_pipeline.runtime_state.desktop_control_enabled)
        self.assertFalse(bridge_server._desktop_control_enabled)

    def test_ollama_status_and_switch_result_sync_across_service_routes_and_handler(
        self,
    ) -> None:
        models_service.runtime_state.last_ollama_status_message = (
            "Ollama daemon failed to release port 11434."
        )
        models_service.runtime_state.last_ollama_switch_result = {
            "ok": False,
            "requires_remediation": True,
            "remediation": "Run systemctl restart ollama",
        }
        self.assertEqual(
            models_service.get_last_ollama_status_message(),
            "Ollama daemon failed to release port 11434.",
        )
        self.assertEqual(
            routes_models.runtime_state.last_ollama_status_message,
            "Ollama daemon failed to release port 11434.",
        )
        self.assertEqual(
            handler.runtime_state.last_ollama_status_message,
            "Ollama daemon failed to release port 11434.",
        )
        self.assertEqual(
            bridge_server._LAST_OLLAMA_STATUS_MESSAGE,
            "Ollama daemon failed to release port 11434.",
        )
        self.assertEqual(
            routes_models.runtime_state.last_ollama_switch_result,
            {
                "ok": False,
                "requires_remediation": True,
                "remediation": "Run systemctl restart ollama",
            },
        )
        self.assertEqual(
            bridge_server._LAST_OLLAMA_SWITCH_RESULT,
            routes_models.runtime_state.last_ollama_switch_result,
        )

    def test_team_latest_run_id_syncs_from_system_service_to_handler(self) -> None:
        run_id = "team_sync_test_001"
        try:
            system_service._store_team_run_snapshot(
                run_id, {"status": "RUNNING", "active_role": "architect"}
            )
            self.assertEqual(handler.runtime_state.team_latest_run_id, run_id)
            self.assertEqual(bridge_server._TEAM_LATEST_RUN_ID, run_id)
        finally:
            with system_service._TEAM_RUNS_LOCK:
                system_service._TEAM_RUNS.pop(run_id, None)

    def test_ephemeral_port_syncs_from_server_to_updater_and_facade(self) -> None:
        server.runtime_state.port = 54321
        self.assertEqual(updater.runtime_state.port, 54321)
        self.assertEqual(bridge_server.PORT, 54321)
        self.assertEqual(bridge_pkg.PORT, 54321)

    def test_sse_client_counters_sync_and_clamp_non_negative(self) -> None:
        bridge_server._ACTIVE_CHAT_SSE_CLIENTS = 3
        self.assertEqual(chat_pipeline.runtime_state.active_chat_sse_clients, 3)
        chat_pipeline.runtime_state.adjust_chat_sse_clients(-1)
        self.assertEqual(bridge_server._ACTIVE_CHAT_SSE_CLIENTS, 2)
        chat_pipeline.runtime_state.adjust_chat_sse_clients(-99)
        self.assertEqual(bridge_server._ACTIVE_CHAT_SSE_CLIENTS, 0)

        bridge_server._ACTIVE_RUNTIME_SSE_CLIENTS = 2
        self.assertEqual(handler.runtime_state.active_runtime_sse_clients, 2)
        handler.runtime_state.adjust_runtime_sse_clients(1)
        self.assertEqual(bridge_server._ACTIVE_RUNTIME_SSE_CLIENTS, 3)

        bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS = 1
        self.assertEqual(handler.runtime_state.active_hub_queue_sse_clients, 1)
        handler.runtime_state.adjust_hub_queue_sse_clients(2)
        self.assertEqual(bridge_server._ACTIVE_HUB_QUEUE_SSE_CLIENTS, 3)

    def test_hardware_cache_invalidation_syncs_across_models_and_system_service(
        self,
    ) -> None:
        system_service.runtime_state.hardware_cache = {"cpu": "TestCPU"}
        system_service.runtime_state.hardware_cache_ts = 12345.0
        self.assertEqual(bridge_server._HARDWARE_CACHE, {"cpu": "TestCPU"})
        models_service._invalidate_deep_hardware_snapshot_cache()
        self.assertIsNone(system_service.runtime_state.hardware_cache)
        self.assertEqual(system_service.runtime_state.hardware_cache_ts, 0.0)
        self.assertIsNone(bridge_server._HARDWARE_CACHE)

    def test_patch_object_on_bridge_server_propagates_and_restores_cleanly(
        self,
    ) -> None:
        orig_port = state.runtime_state.port
        with patch.object(bridge_server, "PORT", 19876):
            self.assertEqual(updater.runtime_state.port, 19876)
            self.assertEqual(bridge_server.PORT, 19876)
        self.assertEqual(updater.runtime_state.port, orig_port)
        self.assertEqual(bridge_server.PORT, orig_port)

        orig_mgr = chat_jobs._chat_job_manager
        sentinel_mgr = object()
        with patch.object(bridge_server, "_chat_job_manager", sentinel_mgr):
            self.assertIs(chat_jobs._chat_job_manager, sentinel_mgr)
            self.assertIs(chat_pipeline._chat_job_manager, sentinel_mgr)
        self.assertIs(chat_jobs._chat_job_manager, orig_mgr)
        self.assertIs(chat_pipeline._chat_job_manager, orig_mgr)


def test_pytest_monkeypatch_on_bridge_server_propagates_and_restores(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    orig_flag = state.runtime_state.desktop_control_enabled
    monkeypatch.setattr(bridge_server, "_desktop_control_enabled", not orig_flag)
    assert chat_pipeline.runtime_state.desktop_control_enabled is (not orig_flag)
    assert bridge_server._desktop_control_enabled is (not orig_flag)
    monkeypatch.undo()
    assert chat_pipeline.runtime_state.desktop_control_enabled is orig_flag
    assert bridge_server._desktop_control_enabled is orig_flag
