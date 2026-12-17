"""Regression tests and stdlib AST/symtable symbol check for desktop/bridge_server.py.

Verifies:
1. Zero undefined global names (F821) and zero shadowed local variables referenced
   before assignment (F823) in ``desktop/bridge_server.py`` via stdlib ``ast`` +
   ``symtable``, with negative-control tests for the static checker itself.
2. Presence and behavior of the four restored module-level helpers:
   - ``get_current_project_path``
   - ``is_ollama_running`` (fast, read-only, non-spawning)
   - ``get_system_hardware_info`` (normalized keys for ``pc_diagnostics``)
   - ``_call_cloud_chat_with_fallback`` (policy-checked 4-tuple delegation)
3. Removal of nested ``_safe_asdict`` shadowing in
   ``PAIBridgeHandler._execute_chat_pipeline_sync`` (bytecode + mocked Model Council).
4. Mocked end-to-end execution of all repaired Desktop Studio workflows:
   - ``/api/mcp_apps/call`` (``graph_affected``, ``graph_reflect_annotate``)
   - ``/api/skills/preview_distill``
   - ``PAIBridgeHandler._run_pc_diagnostic_action({"kind": "doctor"})``
   - ``_run_cowork_step_llm`` cloud fallback
   - ``PAIBridgeHandler._run_humanizer_llm`` cloud fallback
"""

from __future__ import annotations

import ast
import builtins
import json
import symtable
import sys
import threading
import unittest
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Set, Tuple
from unittest.mock import MagicMock, patch

try:
    import _bootstrap  # noqa: F401
except ImportError:
    try:
        import tests._bootstrap  # noqa: F401
    except ImportError:
        pass

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.bridge_server import PAI_BRIDGE_TOKEN, PAIBridgeHandler  # noqa: E402

BRIDGE_SERVER_PATH = REPO_ROOT / "desktop" / "bridge_server.py"

_BUILTIN_NAMES: Set[str] = set(dir(builtins)) | {
    "__annotations__",
    "__builtins__",
    "__cached__",
    "__conditional_annotations__",
    "__doc__",
    "__file__",
    "__loader__",
    "__name__",
    "__package__",
    "__spec__",
}


def find_undefined_globals(
    source: str, filename: str = "<string>"
) -> List[Tuple[str, str]]:
    """Return ``(scope_name, symbol_name)`` pairs for undefined global references (F821)."""
    root_table = symtable.symtable(source, filename, "exec")
    module_defined: Set[str] = set(_BUILTIN_NAMES)
    for sym in root_table.get_symbols():
        if sym.is_assigned() or sym.is_imported() or sym.is_namespace():
            module_defined.add(sym.get_name())

    undefined: List[Tuple[str, str]] = []

    def _walk(table: symtable.SymbolTable, scope_path: str) -> None:
        for sym in table.get_symbols():
            name = sym.get_name()
            if not sym.is_referenced():
                continue
            if table.get_type() == "module":
                if name not in module_defined:
                    undefined.append((scope_path, name))
            elif sym.is_global() and not sym.is_assigned() and not sym.is_imported():
                if name not in module_defined:
                    undefined.append((scope_path, name))
        for child in table.get_children():
            child_path = f"{scope_path}.{child.get_name()}"
            _walk(child, child_path)

    _walk(root_table, "<module>")
    return undefined


def _collect_local_access_lines(
    func_node: ast.AST,
    target_locals: Set[str],
) -> Tuple[Dict[str, int], Dict[str, int]]:
    """Collect earliest Load and Store/Def line numbers for ``target_locals`` inside ``func_node``."""
    first_load: Dict[str, int] = {}
    first_bind: Dict[str, int] = {}

    def _record_load(name: str, lineno: int) -> None:
        if name in target_locals and (
            name not in first_load or lineno < first_load[name]
        ):
            first_load[name] = lineno

    def _record_bind(name: str, lineno: int) -> None:
        if name in target_locals and (
            name not in first_bind or lineno < first_bind[name]
        ):
            first_bind[name] = lineno

    def _visit(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # Nested function name is bound in the enclosing scope; decorators & defaults are evaluated here.
            _record_bind(node.name, getattr(node, "lineno", 0))
            for dec in node.decorator_list:
                _visit(dec)
            for default in node.args.defaults:
                _visit(default)
            for kw_default in node.args.kw_defaults:
                if kw_default is not None:
                    _visit(kw_default)
            return
        if isinstance(node, ast.ClassDef):
            _record_bind(node.name, getattr(node, "lineno", 0))
            for dec in node.decorator_list:
                _visit(dec)
            for base in node.bases:
                _visit(base)
            for kw in node.keywords:
                _visit(kw.value)
            return
        if isinstance(node, ast.Lambda):
            for default in node.args.defaults:
                _visit(default)
            for kw_default in node.args.kw_defaults:
                if kw_default is not None:
                    _visit(kw_default)
            return
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            lineno = getattr(node, "lineno", 0)
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                _record_bind(bound, lineno)
            return
        if isinstance(node, ast.ExceptHandler):
            if node.type is not None:
                _visit(node.type)
            if node.name:
                _record_bind(node.name, getattr(node, "lineno", 0))
            for stmt in node.body:
                _visit(stmt)
            return
        if isinstance(node, ast.Name):
            lineno = getattr(node, "lineno", 0)
            if isinstance(node.ctx, ast.Load):
                _record_load(node.id, lineno)
            elif isinstance(node.ctx, (ast.Store, ast.Del)):
                _record_bind(node.id, lineno)
            return

        for child in ast.iter_child_nodes(node):
            _visit(child)

    for stmt in getattr(func_node, "body", []):
        _visit(stmt)

    return first_load, first_bind


def find_shadowed_unbound_locals(
    source: str, filename: str = "<string>"
) -> List[Tuple[str, str, int, int]]:
    """Return ``(func_name, var_name, load_line, bind_line)`` for shadowed locals read before binding (F823)."""
    tree = ast.parse(source, filename=filename)
    root_table = symtable.symtable(source, filename, "exec")
    module_defined: Set[str] = set(_BUILTIN_NAMES)
    for sym in root_table.get_symbols():
        if sym.is_assigned() or sym.is_imported() or sym.is_namespace():
            module_defined.add(sym.get_name())

    # Map (name, lineno) -> Function symtable for fast lookup
    func_tables: Dict[Tuple[str, int], symtable.SymbolTable] = {}

    def _index_tables(table: symtable.SymbolTable) -> None:
        if table.get_type() == "function":
            func_tables[(table.get_name(), table.get_lineno())] = table
        for child in table.get_children():
            _index_tables(child)

    _index_tables(root_table)

    findings: List[Tuple[str, str, int, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        tbl = func_tables.get((node.name, node.lineno))
        if tbl is None:
            continue
        shadowed_locals: Set[str] = set()
        for sym in tbl.get_symbols():
            if (
                sym.is_local()
                and not sym.is_parameter()
                and not sym.is_global()
                and sym.get_name() in module_defined
            ):
                shadowed_locals.add(sym.get_name())
        if not shadowed_locals:
            continue
        first_load, first_bind = _collect_local_access_lines(node, shadowed_locals)
        for name in sorted(shadowed_locals):
            if (
                name in first_load
                and name in first_bind
                and first_load[name] < first_bind[name]
            ):
                findings.append((node.name, name, first_load[name], first_bind[name]))

    return findings


class TestStaticSymbolVerification(unittest.TestCase):
    """Stdlib AST + symtable check for undefined names and shadowed unbound locals."""

    def test_bridge_server_has_zero_undefined_globals(self):
        source = BRIDGE_SERVER_PATH.read_text(encoding="utf-8")
        undefined = find_undefined_globals(source, filename=str(BRIDGE_SERVER_PATH))
        self.assertEqual(
            undefined,
            [],
            f"Undefined global symbols detected in desktop/bridge_server.py: {undefined}",
        )

    def test_bridge_server_has_zero_shadowed_unbound_locals(self):
        source = BRIDGE_SERVER_PATH.read_text(encoding="utf-8")
        unbound = find_shadowed_unbound_locals(source, filename=str(BRIDGE_SERVER_PATH))
        self.assertEqual(
            unbound,
            [],
            f"Shadowed local variables referenced before assignment in desktop/bridge_server.py: {unbound}",
        )

    def test_negative_control_detects_undefined_global(self):
        bad_src = "def f():\n    return definitely_missing_helper()\n"
        undefined = find_undefined_globals(bad_src)
        self.assertIn(("<module>.f", "definitely_missing_helper"), undefined)

    def test_negative_control_detects_shadowed_unbound_local(self):
        bad_src = (
            "def _safe_asdict(x):\n"
            "    return x\n"
            "def handler(flag):\n"
            "    if flag:\n"
            "        return _safe_asdict(1)\n"
            "    def _safe_asdict(v):\n"
            "        return v\n"
            "    return _safe_asdict(2)\n"
        )
        unbound = find_shadowed_unbound_locals(bad_src)
        self.assertEqual(len(unbound), 1)
        self.assertEqual(unbound[0][0], "handler")
        self.assertEqual(unbound[0][1], "_safe_asdict")
        self.assertLess(unbound[0][2], unbound[0][3])


class TestRestoredBridgeHelpers(unittest.TestCase):
    """Verify existence, bytecode, and unit behavior of all restored helpers."""

    def test_required_helpers_exist_on_module(self):
        for name in (
            "get_current_project_path",
            "is_ollama_running",
            "get_system_hardware_info",
            "_call_cloud_chat_with_fallback",
        ):
            self.assertTrue(
                hasattr(bridge_server, name),
                f"desktop.bridge_server is missing required helper {name!r}",
            )
            self.assertTrue(callable(getattr(bridge_server, name)))

    def test_safe_asdict_not_local_in_execute_chat_pipeline_sync(self):
        code = PAIBridgeHandler._execute_chat_pipeline_sync.__code__
        self.assertNotIn(
            "_safe_asdict",
            code.co_varnames,
            "_safe_asdict must resolve to module-level helper, not a shadowed local variable",
        )

    def test_get_current_project_path_reads_active_project(self):
        with patch.object(
            bridge_server,
            "load_projects_data",
            return_value={"active_project": "  /tmp/demo_proj  ", "projects": []},
        ):
            self.assertEqual(bridge_server.get_current_project_path(), "/tmp/demo_proj")

        with patch.object(bridge_server, "load_projects_data", return_value={}):
            self.assertEqual(bridge_server.get_current_project_path(), "")

    def test_is_ollama_running_read_only_probe_never_spawns(self):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_cm = MagicMock()
        mock_cm.__enter__.return_value = mock_resp
        mock_cm.__exit__.return_value = False

        with (
            patch.object(
                bridge_server.urllib.request, "urlopen", return_value=mock_cm
            ) as mock_open,
            patch.object(bridge_server, "_spawn_ollama_daemon") as mock_spawn,
        ):
            self.assertTrue(bridge_server.is_ollama_running())
            mock_open.assert_called_once()
            mock_spawn.assert_not_called()

        with (
            patch.object(
                bridge_server.urllib.request,
                "urlopen",
                side_effect=urllib.error.URLError("connection refused"),
            ),
            patch.object(bridge_server, "_spawn_ollama_daemon") as mock_spawn,
        ):
            self.assertFalse(bridge_server.is_ollama_running())
            mock_spawn.assert_not_called()

    def test_get_system_hardware_info_normalizes_keys(self):
        sample = {
            "os": "Linux 6.x",
            "cpu": "Test CPU",
            "cores": 8,
            "threads": 16,
            "gpus": ["Test GPU"],
            "ram_total_gb": 32.0,
            "ram_avail_gb": 18.5,
        }
        with patch.object(bridge_server, "detect_system_hardware", return_value=sample):
            info = bridge_server.get_system_hardware_info()
        self.assertEqual(info["cpu_cores"], 8)
        self.assertEqual(info["cpu_threads"], 16)
        self.assertEqual(info["ram_available_gb"], 18.5)
        self.assertEqual(info["ram_total_gb"], 32.0)
        # Must not mutate the source dict
        self.assertNotIn("cpu_cores", sample)

    def test_get_system_hardware_info_handles_missing_avail_ram(self):
        sample = {
            "os": "Linux 6.x",
            "cpu": "Fallback CPU",
            "cores": 4,
            "threads": 4,
            "gpus": [],
            "ram_total_gb": 16.0,
        }
        with patch.object(bridge_server, "detect_system_hardware", return_value=sample):
            info = bridge_server.get_system_hardware_info()
        self.assertEqual(info["cpu_cores"], 4)
        self.assertEqual(info["cpu_threads"], 4)
        self.assertEqual(info["ram_available_gb"], "-")

    def test_call_cloud_chat_with_fallback_policy_guards_and_delegation(self):
        # Negative control 1: internet disabled
        with (
            patch.object(bridge_server, "is_internet_enabled", return_value=False),
            patch.object(bridge_server, "has_usable_cloud_keys", return_value=True),
            patch.object(bridge_server, "query_cloud_ai") as mock_q,
        ):
            ok, reply, used_m, err = bridge_server._call_cloud_chat_with_fallback(
                "gpt-4o", "hello"
            )
            self.assertFalse(ok)
            self.assertEqual(reply, "")
            self.assertIn("Internet", err)
            mock_q.assert_not_called()

        # Negative control 2: no usable cloud keys
        with (
            patch.object(bridge_server, "is_internet_enabled", return_value=True),
            patch.object(bridge_server, "has_usable_cloud_keys", return_value=False),
            patch.object(bridge_server, "query_cloud_ai") as mock_q,
        ):
            ok, reply, used_m, err = bridge_server._call_cloud_chat_with_fallback(
                "gpt-4o", "hello"
            )
            self.assertFalse(ok)
            self.assertEqual(reply, "")
            self.assertIn("keys", err.lower())
            mock_q.assert_not_called()

        # Positive path: local model falls back to active cloud model
        with (
            patch.object(bridge_server, "is_internet_enabled", return_value=True),
            patch.object(bridge_server, "has_usable_cloud_keys", return_value=True),
            patch.object(bridge_server, "is_cloud_model", return_value=False),
            patch.object(
                bridge_server,
                "get_active_cloud_model",
                return_value="openai/gpt-4o-mini",
            ),
            patch.object(
                bridge_server, "query_cloud_ai", return_value=(True, "cloud answer")
            ) as mock_q,
        ):
            ok, reply, used_m, err = bridge_server._call_cloud_chat_with_fallback(
                "llama3.2:3b",
                "Explain X",
                history=[{"role": "user", "content": "Prior question"}],
                system_prompt="Be concise.",
            )
            self.assertTrue(ok)
            self.assertEqual(reply, "cloud answer")
            self.assertEqual(used_m, "openai/gpt-4o-mini")
            self.assertEqual(err, "")
            mock_q.assert_called_once()
            call_kwargs = mock_q.call_args.kwargs
            self.assertEqual(call_kwargs["model"], "openai/gpt-4o-mini")
            self.assertEqual(call_kwargs["system_prompt"], "Be concise.")
            self.assertIn("Prior question", call_kwargs["prompt"])


@dataclass
class _DummyCouncilResult:
    synthesis: str = "Synthesized council verdict."
    formatted_markdown: str = "### Council Verdict\nSynthesized council verdict."
    models: List[str] = field(default_factory=lambda: ["model-a", "model-b"])
    agreements: List[str] = field(default_factory=lambda: ["Point A"])
    disagreements: List[str] = field(default_factory=list)


@dataclass
class _DummyAffected:
    files: List[str] = field(default_factory=lambda: ["app.py"])
    impacted_nodes: List[str] = field(default_factory=lambda: ["fn_a"])


@dataclass
class _DummyOutcomeRecord:
    outcome: str = "useful"
    note: str = "verified"


class TestRepairedDesktopWorkflows(unittest.TestCase):
    """End-to-end mocked tests for all five repaired workflows."""

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _post_json(self, path: str, payload: dict) -> Tuple[int, dict]:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-PAI-Token": PAI_BRIDGE_TOKEN,
            },
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_model_council_returns_is_council_true_without_unbound_local(self):
        handler = PAIBridgeHandler.__new__(PAIBridgeHandler)
        dummy_council = _DummyCouncilResult()
        with (
            patch.object(bridge_server, "is_internet_enabled", return_value=False),
            patch.object(bridge_server, "is_factcheck_enabled", return_value=False),
            patch.object(
                bridge_server, "get_current_model", return_value="llama3.2:3b"
            ),
            patch.object(
                bridge_server._council_runner, "run", return_value=dummy_council
            ),
        ):
            res = handler._execute_chat_pipeline_sync(
                {
                    "prompt": "/council Compare architecture options",
                    "is_council_mode": True,
                    "history": [],
                }
            )
        self.assertTrue(res.get("success"))
        self.assertTrue(res.get("is_council"))
        self.assertEqual(res.get("response"), "Synthesized council verdict.")
        self.assertIsInstance(res.get("temporal_eval"), dict)

    def test_mcp_apps_call_graph_affected_and_reflect_annotate(self):
        mock_gb = MagicMock()
        mock_gb.affected.return_value = _DummyAffected()
        mock_gb.reflector.record_outcome.return_value = _DummyOutcomeRecord()

        with (
            patch.object(
                bridge_server,
                "load_projects_data",
                return_value={"active_project": "/tmp/mock_ws", "projects": []},
            ),
            patch.object(
                bridge_server,
                "_get_workspace_graph_bridge",
                return_value=mock_gb,
            ) as mock_get_gb,
        ):
            status1, body1 = self._post_json(
                "/api/mcp_apps/call",
                {"name": "graph_affected", "arguments": {"files": ["app.py"]}},
            )
            self.assertEqual(status1, 200)
            self.assertTrue(body1.get("success"))
            self.assertEqual(body1["structuredContent"]["files"], ["app.py"])
            mock_get_gb.assert_called_with("/tmp/mock_ws")

            status2, body2 = self._post_json(
                "/api/mcp_apps/call",
                {
                    "name": "graph_reflect_annotate",
                    "confirm": True,
                    "arguments": {
                        "outcome": "useful",
                        "note": "verified",
                        "code_node_ids": ["n1"],
                    },
                },
            )
            self.assertEqual(status2, 200)
            self.assertTrue(body2.get("success"))
            self.assertEqual(body2["structuredContent"]["outcome"], "useful")

    def test_skills_preview_distill_uses_is_ollama_running(self):
        with (
            patch.object(
                bridge_server, "get_current_model", return_value="llama3.2:3b"
            ),
            patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=([{"name": "llama3.2:3b"}], None),
            ),
            patch.object(
                bridge_server, "_can_route_model_via_cloud", return_value=False
            ),
            patch.object(
                bridge_server, "is_ollama_running", return_value=False
            ) as mock_probe,
            patch.object(
                bridge_server._skill_learner,
                "distill_workflow_draft",
                return_value={
                    "success": True,
                    "name": "Demo Skill",
                    "skill_md": "# Demo",
                },
            ),
        ):
            status, body = self._post_json(
                "/api/skills/preview_distill",
                {"prompt": "Summarize logs", "response": "Done", "use_llm": True},
            )
        self.assertEqual(status, 200)
        self.assertTrue(body.get("success"))
        mock_probe.assert_called_once()

    def test_pc_diagnostic_doctor_action_succeeds(self):
        handler = PAIBridgeHandler.__new__(PAIBridgeHandler)
        sample_hw = {
            "os": "Linux Test",
            "cpu": "Mock Xeon",
            "cores": 8,
            "threads": 16,
            "gpus": ["Mock GPU"],
            "ram_total_gb": 32.0,
            "ram_avail_gb": 20.0,
        }
        with (
            patch.object(
                bridge_server, "detect_system_hardware", return_value=sample_hw
            ),
            patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=([{"name": "m1"}], None),
            ),
            patch.object(bridge_server, "is_ollama_running", return_value=True),
            patch.object(
                bridge_server.pc_diagnostics,
                "get_battery_power_report",
                return_value={"markdown": "Battery OK"},
            ),
            patch.object(
                bridge_server.pc_diagnostics,
                "get_disk_storage_report",
                return_value={"markdown": "Disk OK"},
            ),
            patch.object(
                bridge_server.pc_diagnostics,
                "get_wifi_full_report",
                return_value={"markdown": "WiFi OK"},
            ),
        ):
            res = handler._run_pc_diagnostic_action({"kind": "doctor"})
        self.assertTrue(res.get("success"))
        self.assertEqual(res.get("kind"), "doctor")
        md = res.get("markdown", "")
        self.assertIn("8C / 16T", md)
        self.assertIn("20.0 GB free / 32.0 GB total", md)
        self.assertIn("Online (127.0.0.1:11434)", md)

    def test_cowork_step_llm_cloud_fallback_succeeds(self):
        with (
            patch.object(
                bridge_server, "get_current_model", return_value="llama3.2:3b"
            ),
            patch.object(
                bridge_server, "_can_route_model_via_cloud", return_value=False
            ),
            patch.object(bridge_server, "is_cloud_model", return_value=False),
            patch.object(
                bridge_server,
                "_execute_local_ollama_query",
                return_value=(False, "offline"),
            ),
            patch.object(bridge_server, "is_internet_enabled", return_value=True),
            patch.object(bridge_server, "has_usable_cloud_keys", return_value=True),
            patch.object(
                bridge_server,
                "get_active_cloud_model",
                return_value="openai/gpt-4o-mini",
            ),
            patch.object(
                bridge_server,
                "query_cloud_ai",
                return_value=(True, "Cowork cloud fallback reply"),
            ) as mock_q,
        ):
            ok, reply = bridge_server._run_cowork_step_llm(
                "System instructions",
                "Execute step 1",
                num_ctx=4096,
                max_tokens=512,
            )
        self.assertTrue(ok)
        self.assertEqual(reply, "Cowork cloud fallback reply")
        mock_q.assert_called_once()

    def test_humanizer_llm_cloud_fallback_succeeds(self):
        handler = PAIBridgeHandler.__new__(PAIBridgeHandler)
        with (
            patch.object(
                bridge_server, "get_current_model", return_value="llama3.2:3b"
            ),
            patch.object(
                bridge_server, "_can_route_model_via_cloud", return_value=False
            ),
            patch.object(bridge_server, "is_cloud_model", return_value=False),
            patch.object(
                handler, "_pick_humanizer_local_model", return_value=(None, False)
            ),
            patch.object(bridge_server, "is_internet_enabled", return_value=True),
            patch.object(bridge_server, "has_usable_cloud_keys", return_value=True),
            patch.object(
                bridge_server,
                "get_active_cloud_model",
                return_value="openai/gpt-4o-mini",
            ),
            patch.object(
                bridge_server,
                "query_cloud_ai",
                return_value=(True, "Humanized cloud reply"),
            ) as mock_q,
        ):
            ok, reply = handler._run_humanizer_llm("Humanize system", "Draft text")
        self.assertTrue(ok)
        self.assertEqual(reply, "Humanized cloud reply")
        mock_q.assert_called_once()


if __name__ == "__main__":
    unittest.main()
