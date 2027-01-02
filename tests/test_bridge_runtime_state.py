"""Regression tests for BridgeRuntimeState, explicit imports, and bridge_server facade."""

from __future__ import annotations

import ast
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest
from typing import Any
from unittest.mock import patch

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


class TestNoNamespaceFloodingAndStaticGuards(unittest.TestCase):
    """Verify namespace flooding and F821 suppressions are removed."""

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
        routes_system.post_desktop_control_toggle(_FakeHandler(), ctx_enable)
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
        routes_system.post_desktop_control_toggle(_FakeHandler(), ctx_disable)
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

    def test_setattr_monkeypatch_on_bridge_server_propagates_and_restores(
        self,
    ) -> None:
        orig_flag = bridge_server._desktop_control_enabled
        try:
            bridge_server._desktop_control_enabled = not orig_flag
            self.assertIs(
                chat_pipeline.runtime_state.desktop_control_enabled, not orig_flag
            )
            self.assertIs(bridge_server._desktop_control_enabled, not orig_flag)
        finally:
            bridge_server._desktop_control_enabled = orig_flag
        self.assertIs(chat_pipeline.runtime_state.desktop_control_enabled, orig_flag)
        self.assertIs(bridge_server._desktop_control_enabled, orig_flag)

    def test_controller_reimport_after_sys_modules_eviction_tracks_patches(
        self,
    ) -> None:
        import importlib

        mod_name = "desktop.bridge.controllers.mcp_probe"
        first_mod = importlib.import_module(mod_name)
        bridge_pkg._sync_side_effect_imports()
        orig_hub = bridge_server._mcp_hub
        sentinel_a = object()
        sentinel_b = object()

        try:
            sys.modules.pop(mod_name, None)
            with patch.object(bridge_server, "_mcp_hub", sentinel_a):
                reimported = importlib.import_module(mod_name)
                self.assertIsNot(reimported, first_mod)
                self.assertIs(reimported._mcp_hub, sentinel_a)
            # Exiting patch.object must restore reimported controller, not only stale first_mod.
            self.assertIs(reimported._mcp_hub, orig_hub)
            # Subsequent direct setattr patch must also propagate to reimported controller.
            bridge_server._mcp_hub = sentinel_b
            self.assertIs(reimported._mcp_hub, sentinel_b)
        finally:
            bridge_server._mcp_hub = orig_hub
        self.assertIs(importlib.import_module(mod_name)._mcp_hub, orig_hub)

    def test_sys_modules_eviction_without_reimport_preserves_route_patch_propagation(
        self,
    ) -> None:
        import importlib

        route_mod_name = "desktop.bridge.routes.update"
        updater_mod_name = "desktop.bridge.updater"
        route_mod = importlib.import_module(route_mod_name)
        updater_mod = importlib.import_module(updater_mod_name)
        bridge_pkg._sync_side_effect_imports()
        orig_mgr = bridge_server._update_manager
        sentinel_a = object()

        try:
            sys.modules.pop(route_mod_name, None)
            sys.modules.pop(updater_mod_name, None)
            with patch.object(bridge_server, "_update_manager", sentinel_a):
                self.assertIs(route_mod._update_manager, sentinel_a)
                self.assertIs(updater_mod._update_manager, sentinel_a)
            self.assertIs(route_mod._update_manager, orig_mgr)
            self.assertIs(updater_mod._update_manager, orig_mgr)
        finally:
            sys.modules.setdefault(updater_mod_name, updater_mod)
            sys.modules.setdefault(route_mod_name, route_mod)
            bridge_server._update_manager = orig_mgr

    def test_run_chat_pipeline_sync_honors_both_controller_and_handler_patches(
        self,
    ) -> None:
        from desktop.bridge.controllers import chat as chat_controller

        handler = bridge_server.PAIBridgeHandler.__new__(bridge_server.PAIBridgeHandler)
        ctrl_result = {"success": True, "source": "controller_patch"}
        handler_result = {"success": True, "source": "handler_patch"}

        with patch.object(
            chat_controller,
            "execute_chat_pipeline_sync",
            return_value=ctrl_result,
        ) as mock_ctrl:
            res = chat_controller._run_chat_pipeline_sync(
                handler, {"prompt": "hi"}, task_id="t1"
            )
            self.assertEqual(res, ctrl_result)
            mock_ctrl.assert_called_once_with({"prompt": "hi"}, task_id="t1")

        with patch.object(
            bridge_server.PAIBridgeHandler,
            "_execute_chat_pipeline_sync",
            return_value=handler_result,
        ) as mock_handler:
            res = chat_controller._run_chat_pipeline_sync(
                handler, {"prompt": "hi"}, task_id="t2"
            )
            self.assertEqual(res, handler_result)
            mock_handler.assert_called_once_with({"prompt": "hi"}, task_id="t2")


def _iter_production_desktop_files() -> list[pathlib.Path]:
    files: list[pathlib.Path] = []
    for py_file in sorted((REPO_ROOT / "desktop").rglob("*.py")):
        if {
            "tests",
            "scripts",
            "target",
            "node_modules",
            "__pycache__",
            ".venv",
        }.intersection(py_file.relative_to(REPO_ROOT / "desktop").parts):
            continue
        files.append(py_file)
    return files


def _module_name_for_path(py_file: pathlib.Path) -> str:
    rel = py_file.relative_to(REPO_ROOT).as_posix()[:-3]
    mod = rel.replace("/", ".")
    if mod.endswith(".__init__"):
        mod = mod[:-9]
    return mod


def _resolve_relative_import(
    importer: str, is_pkg: bool, level: int, module: str | None
) -> str:
    parts = importer.split(".")
    base = parts if is_pkg else parts[:-1]
    if level > 1:
        base = base[: -(level - 1)]
    if module:
        return ".".join([*base, *module.split(".")])
    return ".".join(base)


def _tarjan_sccs(graph: dict[str, set[str]]) -> list[list[str]]:
    index = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    def strongconnect(node: str) -> None:
        nonlocal index
        indices[node] = index
        lowlink[node] = index
        index += 1
        stack.append(node)
        on_stack.add(node)

        for nxt in sorted(graph.get(node, ())):
            if nxt not in indices:
                strongconnect(nxt)
                lowlink[node] = min(lowlink[node], lowlink[nxt])
            elif nxt in on_stack:
                lowlink[node] = min(lowlink[node], indices[nxt])

        if lowlink[node] == indices[node]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == node:
                    break
            sccs.append(comp)

    for node in sorted(graph):
        if node not in indices:
            strongconnect(node)
    return sccs


class TestBridgeArchitectureGuards(unittest.TestCase):
    """Automated AST checks enforcing acyclic layering, size budgets, route hygiene, and error boundaries."""

    def test_production_inventory_excludes_generated_outputs_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            generated = root / "desktop" / "src-tauri" / "target" / "generated.py"
            generated.parent.mkdir(parents=True)
            generated.write_bytes(bytes([0xFF]))
            source = root / "desktop" / "production.py"
            source.write_bytes(bytes([0xFF]))
            with patch(__name__ + ".REPO_ROOT", root):
                self.assertEqual(_iter_production_desktop_files(), [source])
                with self.assertRaises(UnicodeDecodeError):
                    source.read_text(encoding="utf-8")

    def test_zero_static_and_lazy_import_cycles_across_desktop(self) -> None:
        prod_files = _iter_production_desktop_files()
        mod_to_file = {_module_name_for_path(p): p for p in prod_files}
        graph: dict[str, set[str]] = {m: set() for m in mod_to_file}

        for mod, py_file in mod_to_file.items():
            is_pkg = py_file.name == "__init__.py"
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name in mod_to_file and alias.name != mod:
                            graph[mod].add(alias.name)
                elif isinstance(node, ast.ImportFrom):
                    if node.level > 0:
                        target = _resolve_relative_import(
                            mod, is_pkg, node.level, node.module
                        )
                    else:
                        target = node.module or ""
                    if target in mod_to_file and target != mod:
                        graph[mod].add(target)
                    for alias in node.names:
                        cand = f"{target}.{alias.name}" if target else alias.name
                        if cand in mod_to_file and cand != mod:
                            graph[mod].add(cand)

        cycles = [sorted(c) for c in _tarjan_sccs(graph) if len(c) > 1]
        self.assertEqual(
            cycles,
            [],
            f"Detected static/lazy import cycle(s) in desktop/: {cycles}",
        )

    def test_bridge_module_and_function_size_budgets(self) -> None:
        max_file_loc = 1500
        max_func_loc = 250
        oversized_files: list[tuple[str, int]] = []
        oversized_funcs: list[tuple[str, str, int]] = []

        for py_file in sorted(BRIDGE_DIR.rglob("*.py")):
            rel = py_file.relative_to(REPO_ROOT).as_posix()
            text = py_file.read_text(encoding="utf-8")
            line_count = len(text.splitlines())
            if line_count > max_file_loc:
                oversized_files.append((rel, line_count))
            tree = ast.parse(text, filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    end = getattr(node, "end_lineno", node.lineno) or node.lineno
                    span = end - node.lineno + 1
                    if span > max_func_loc:
                        oversized_funcs.append((rel, node.name, span))

        self.assertEqual(
            oversized_files,
            [],
            f"Bridge modules exceeding {max_file_loc} LOC: {oversized_files}",
        )
        self.assertEqual(
            oversized_funcs,
            [],
            f"Bridge functions exceeding {max_func_loc} LOC: {oversized_funcs}",
        )

    def test_no_numbered_route_wrappers_or_handler_mixin_dispatch(self) -> None:
        self.assertFalse(
            (BRIDGE_DIR / "handler_methods.py").exists(),
            "desktop/bridge/handler_methods.py must remain deleted",
        )
        numbered_re = re.compile(r"^_(get|post|put|delete|patch)_route_\d+$")
        numbered_wrappers: list[tuple[str, str]] = []
        handler_attr_calls: list[tuple[str, int, str]] = []

        for py_file in sorted((BRIDGE_DIR / "routes").rglob("*.py")):
            rel = py_file.relative_to(REPO_ROOT).as_posix()
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if numbered_re.match(node.name):
                        numbered_wrappers.append((rel, node.name))
                elif (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "self"
                    and node.attr.startswith("_handle_")
                ):
                    handler_attr_calls.append((rel, node.lineno, node.attr))

        self.assertEqual(
            numbered_wrappers,
            [],
            f"Found numbered route wrappers: {numbered_wrappers}",
        )
        self.assertEqual(
            handler_attr_calls,
            [],
            f"Found self._handle_* calls in routes/: {handler_attr_calls}",
        )

        # Verify PAIBridgeHandler has no _handle_* domain methods
        handler_file = BRIDGE_DIR / "handler.py"
        handler_tree = ast.parse(
            handler_file.read_text(encoding="utf-8"), filename=str(handler_file)
        )
        domain_methods: list[str] = []
        for node in handler_tree.body:
            if isinstance(node, ast.ClassDef) and node.name == "PAIBridgeHandler":
                for item in node.body:
                    if isinstance(
                        item, (ast.FunctionDef, ast.AsyncFunctionDef)
                    ) and item.name.startswith("_handle_"):
                        domain_methods.append(item.name)
        self.assertEqual(
            domain_methods,
            [],
            f"PAIBridgeHandler must not define domain _handle_* methods: {domain_methods}",
        )

    def test_no_silent_broad_exception_handlers_in_critical_boundaries(self) -> None:
        def _is_broad_handler(exc_handler: ast.ExceptHandler) -> bool:
            if exc_handler.type is None:
                return True
            if isinstance(exc_handler.type, ast.Name) and exc_handler.type.id in (
                "Exception",
                "BaseException",
            ):
                return True
            if isinstance(exc_handler.type, ast.Tuple):
                return any(
                    isinstance(elt, ast.Name)
                    and elt.id in ("Exception", "BaseException")
                    for elt in exc_handler.type.elts
                )
            return False

        def _is_silent_body(stmts: list[ast.stmt]) -> bool:
            for stmt in stmts:
                if isinstance(stmt, (ast.Pass, ast.Continue, ast.Break, ast.Return)):
                    continue
                if isinstance(stmt, ast.Raise):
                    return False
                # Any call (e.g. logger.warning / _log.error / handler._send_json) makes it observable
                if any(isinstance(sub, ast.Call) for sub in ast.walk(stmt)):
                    return False
            return True

        targets: list[tuple[pathlib.Path, str | None]] = [
            (REPO_ROOT / "desktop" / "apply_pending_update.py", None),
            (BRIDGE_DIR / "controllers" / "chat.py", "handle_chat_stream"),
        ]
        silent_broad: list[tuple[str, int]] = []
        for py_file, fn_name in targets:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            roots: list[ast.AST] = []
            if fn_name is None:
                roots.append(tree)
            else:
                for node in ast.walk(tree):
                    if (
                        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and node.name == fn_name
                    ):
                        roots.append(node)
                self.assertTrue(
                    roots, f"Expected function {fn_name} in {py_file.as_posix()}"
                )
            for root_node in roots:
                for node in ast.walk(root_node):
                    if (
                        isinstance(node, ast.ExceptHandler)
                        and _is_broad_handler(node)
                        and _is_silent_body(node.body)
                    ):
                        silent_broad.append(
                            (py_file.relative_to(REPO_ROOT).as_posix(), node.lineno)
                        )

        self.assertEqual(
            silent_broad,
            [],
            f"Found silent broad except Exception blocks: {silent_broad}",
        )
