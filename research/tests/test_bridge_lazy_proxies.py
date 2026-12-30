"""Regression tests for lazy module, symbol, and singleton proxies in desktop/bridge_server.py."""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace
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

import desktop.bridge_server as bridge_server  # noqa: E402

BRIDGE_SERVER_PATH = REPO_ROOT / "desktop" / "bridge_server.py"


class TestBridgeLazyImportIsolation(unittest.TestCase):
    """Verify cold import of desktop.bridge_server defers optional research modules and singletons."""

    def test_signed_bridge_import_does_not_create_bytecode_cache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "cache_probe_before.py").write_text("VALUE = 1\n", encoding="utf-8")
            (root / "cache_probe_after.py").write_text("VALUE = 2\n", encoding="utf-8")
            cache = root / "cache"
            env = os.environ.copy()
            env.pop("PYTHONDONTWRITEBYTECODE", None)
            env["PYTHONPYCACHEPREFIX"] = str(cache)
            script = (
                "import sys; "
                f"sys.path.insert(0, {str(root)!r}); "
                "import cache_probe_before; import desktop.bridge_server; "
                "import cache_probe_after"
            )
            proc = subprocess.run(
                [sys.executable, "-c", script],
                cwd=REPO_ROOT,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(list(cache.rglob("cache_probe_before.*.pyc")))
            self.assertFalse(list(cache.rglob("cache_probe_after.*.pyc")))

    HEAVY_OPTIONAL_MODULES = (
        "research.humanizer_engine",
        "research.cloud_ai",
        "research.finetune_studio",
        "research.cowork",
        "research.desktop_control",
        "humanizer_engine",
        "cloud_ai",
        "finetune_studio",
        "cowork",
        "desktop_control",
    )

    def test_fresh_import_does_not_load_heavy_optional_modules_until_accessed(
        self,
    ) -> None:
        script = f"""
import json, sys
import desktop.bridge_server as bs

before_all_research = sorted(k for k in sys.modules if k == "research" or k.startswith("research."))
before_heavy = [m for m in {list(self.HEAVY_OPTIONAL_MODULES)!r} if m in sys.modules]
preset_done_before = bs._PRESET_SEED_DONE

# Accessing/calling a symbol should trigger only the required module
_ = bs.AIDetector()
after_humanizer_loaded = ("research.humanizer_engine" in sys.modules) or ("humanizer_engine" in sys.modules)
still_unloaded = [
    m for m in ("research.finetune_studio", "research.cowork", "research.desktop_control")
    if m in sys.modules
]

print(json.dumps({{
    "before_all_research": before_all_research,
    "before_heavy": before_heavy,
    "preset_done_before": preset_done_before,
    "after_humanizer_loaded": after_humanizer_loaded,
    "still_unloaded": still_unloaded,
}}))
"""
        sub_env = os.environ.copy()
        sub_env["PYTHONIOENCODING"] = "utf-8"
        out = subprocess.check_output(
            [sys.executable, "-c", script],
            cwd=str(REPO_ROOT),
            text=True,
            encoding="utf-8",
            errors="replace",
            env=sub_env,
            timeout=30,
        )
        data = json.loads(out.strip().splitlines()[-1])
        self.assertEqual(
            data["before_all_research"],
            [],
            f"Eager research imports detected: {data['before_all_research']}",
        )
        self.assertEqual(
            data["before_heavy"],
            [],
            f"Heavy optional modules loaded on import: {data['before_heavy']}",
        )
        self.assertFalse(
            data["preset_done_before"],
            "Agency preset seeding should not run during module import",
        )
        self.assertTrue(
            data["after_humanizer_loaded"],
            "Accessing AIDetector should lazily load humanizer_engine",
        )
        self.assertEqual(
            data["still_unloaded"],
            [],
            f"Unrelated modules loaded unexpectedly: {data['still_unloaded']}",
        )

    def test_health_endpoint_does_not_trigger_research_imports(self) -> None:
        script = """
import json, sys, threading, urllib.request
from http.server import ThreadingHTTPServer
import desktop.bridge_server as bs

srv = ThreadingHTTPServer(("127.0.0.1", 0), bs.PAIBridgeHandler)
port = srv.server_address[1]
t = threading.Thread(target=srv.serve_forever, daemon=True)
t.start()
try:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/health",
        headers={"X-PAI-Token": bs.PAI_BRIDGE_TOKEN},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        status = resp.status
        body = json.loads(resp.read().decode("utf-8"))
finally:
    srv.shutdown()
    srv.server_close()

loaded = sorted(k for k in sys.modules if k == "research" or k.startswith("research."))
print(json.dumps({"status": status, "body": body, "loaded": loaded}))
"""
        sub_env = os.environ.copy()
        sub_env["PYTHONIOENCODING"] = "utf-8"
        out = subprocess.check_output(
            [sys.executable, "-c", script],
            cwd=str(REPO_ROOT),
            text=True,
            encoding="utf-8",
            errors="replace",
            env=sub_env,
            timeout=30,
        )
        data = json.loads(out.strip().splitlines()[-1])
        self.assertEqual(data["status"], 200)
        self.assertTrue(data["body"].get("ok"))
        self.assertEqual(
            data["loaded"],
            [],
            f"/api/health triggered research imports: {data['loaded']}",
        )

    NON_BOOT_BRIDGE_MODULES = (
        "desktop.bridge.chat_jobs",
        "desktop.bridge.chat_pipeline",
        "desktop.bridge.events",
        "desktop.bridge.handler_methods",
        "desktop.bridge.models_service",
        "desktop.bridge.openai_local",
        "desktop.bridge.presets",
        "desktop.bridge.prompts",
        "desktop.bridge.system_service",
        "desktop.bridge.updater",
    )

    NON_BOOT_ROUTE_MODULES = (
        "desktop.bridge.routes.agents",
        "desktop.bridge.routes.chat",
        "desktop.bridge.routes.cloud",
        "desktop.bridge.routes.cowork",
        "desktop.bridge.routes.diagnostics",
        "desktop.bridge.routes.mcp",
        "desktop.bridge.routes.models",
        "desktop.bridge.routes.presets",
        "desktop.bridge.routes.projects",
        "desktop.bridge.routes.rag",
        "desktop.bridge.routes.static",
        "desktop.bridge.routes.system",
        "desktop.bridge.routes.update",
    )

    NON_BOOT_LEAF_MODULES = (
        "desktop.attachment_vault",
        "desktop.platform_ops",
        "desktop.apply_pending_update",
        "sqlite3",
    )

    def test_cold_import_and_health_keep_non_boot_bridge_and_route_modules_unloaded(
        self,
    ) -> None:
        script = f"""
import json, sys, threading, urllib.request
from http.server import ThreadingHTTPServer
import desktop.bridge_server as bs

watched = {list(self.NON_BOOT_BRIDGE_MODULES + self.NON_BOOT_ROUTE_MODULES + self.NON_BOOT_LEAF_MODULES)!r}
loaded_after_import = [m for m in watched if m in sys.modules]

srv = ThreadingHTTPServer(("127.0.0.1", 0), bs.PAIBridgeHandler)
port = srv.server_address[1]
t = threading.Thread(target=srv.serve_forever, kwargs={{"poll_interval": 0.05}}, daemon=True)
t.start()
try:
    req = urllib.request.Request(
        f"http://127.0.0.1:{{port}}/api/health",
        headers={{"X-PAI-Token": bs.PAI_BRIDGE_TOKEN}},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        status = resp.status
        body = json.loads(resp.read().decode("utf-8"))
finally:
    srv.shutdown()
    srv.server_close()

loaded_after_health = [m for m in watched if m in sys.modules]
print(json.dumps({{
    "status": status,
    "body": body,
    "loaded_after_import": loaded_after_import,
    "loaded_after_health": loaded_after_health,
}}))
"""
        sub_env = os.environ.copy()
        sub_env["PYTHONIOENCODING"] = "utf-8"
        out = subprocess.check_output(
            [sys.executable, "-c", script],
            cwd=str(REPO_ROOT),
            text=True,
            encoding="utf-8",
            errors="replace",
            env=sub_env,
            timeout=30,
        )
        data = json.loads(out.strip().splitlines()[-1])
        self.assertEqual(data["status"], 200)
        self.assertTrue(data["body"].get("ok"))
        self.assertEqual(
            data["loaded_after_import"],
            [],
            f"Non-boot modules eagerly loaded on import: {data['loaded_after_import']}",
        )
        self.assertEqual(
            data["loaded_after_health"],
            [],
            f"Non-boot modules loaded by /api/health: {data['loaded_after_health']}",
        )

    def test_deferred_patch_propagation_replays_when_lazy_module_loads(self) -> None:
        script = """
import json, sys
import desktop.bridge_server as bs

assert "desktop.bridge.prompts" not in sys.modules
sentinel = lambda raw: f"patched:{raw}"
bs.normalize_prompt_command = sentinel
assert "desktop.bridge.prompts" not in sys.modules

# Trigger lazy load of desktop.bridge.prompts and verify patch was replayed
store_cls = bs.PromptTemplateStore
import desktop.bridge.prompts as prompts_mod
replayed = prompts_mod.normalize_prompt_command is sentinel

# Delete patch and verify original symbol is restored cleanly
del bs.normalize_prompt_command
restored = prompts_mod.normalize_prompt_command is not sentinel and callable(prompts_mod.normalize_prompt_command)

print(json.dumps({
    "replayed": replayed,
    "restored": restored,
    "store_cls": store_cls.__name__,
}))
"""
        sub_env = os.environ.copy()
        sub_env["PYTHONIOENCODING"] = "utf-8"
        out = subprocess.check_output(
            [sys.executable, "-c", script],
            cwd=str(REPO_ROOT),
            text=True,
            encoding="utf-8",
            errors="replace",
            env=sub_env,
            timeout=30,
        )
        data = json.loads(out.strip().splitlines()[-1])
        self.assertTrue(data["replayed"])
        self.assertTrue(data["restored"])
        self.assertEqual(data["store_cls"], "PromptTemplateStore")

    def test_atexit_shutdown_does_not_load_memory_optimizer_or_research_modules(
        self,
    ) -> None:
        script = """
import atexit, json, sys
import desktop.bridge_server as bs

atexit._run_exitfuncs()

proxy_resolved = bs.memory_optimizer._peek_resolved() is not None
loaded_research = sorted(
    k for k in sys.modules if k == "research" or k.startswith("research.")
)
bare_loaded = "memory_optimizer" in sys.modules
print(json.dumps({
    "proxy_resolved": proxy_resolved,
    "loaded_research": loaded_research,
    "bare_loaded": bare_loaded,
}))
"""
        sub_env = os.environ.copy()
        sub_env["PYTHONIOENCODING"] = "utf-8"
        out = subprocess.check_output(
            [sys.executable, "-c", script],
            cwd=str(REPO_ROOT),
            text=True,
            encoding="utf-8",
            errors="replace",
            env=sub_env,
            timeout=30,
        )
        data = json.loads(out.strip().splitlines()[-1])
        self.assertFalse(
            data["proxy_resolved"],
            "atexit shutdown should not resolve unloaded memory_optimizer proxy",
        )
        self.assertEqual(
            data["loaded_research"],
            [],
            f"atexit shutdown triggered research imports: {data['loaded_research']}",
        )
        self.assertFalse(
            data["bare_loaded"],
            "atexit shutdown should not import bare memory_optimizer",
        )


class TestBridgeLazyProxySemantics(unittest.TestCase):
    """Verify proxy thread safety, isinstance, dual-mode resolution, and mock.patch.object."""

    def test_dual_mode_lazy_resolution_mode2_bare_fallback(self) -> None:
        orig_import = importlib.import_module

        def fake_import(name: str, package: str | None = None):
            if name.startswith("research."):
                raise ImportError(f"Simulated flat deployment: {name}")
            return orig_import(name, package)

        spec = importlib.util.spec_from_file_location(
            "bridge_server_lazy_mode2_test", str(BRIDGE_SERVER_PATH)
        )
        mod = importlib.util.module_from_spec(spec)
        with patch("importlib.import_module", side_effect=fake_import):
            spec.loader.exec_module(mod)
            # Trigger lazy resolution while in Mode 2
            self.assertIn("openai", mod.CLOUD_PROVIDERS)
            self.assertTrue(callable(mod.query_cloud_ai))
            self.assertTrue(hasattr(mod.net_guard, "validate_url"))

    def test_isinstance_and_instantiation_on_lazy_class_proxies(self) -> None:
        claim = bridge_server.FactualClaim(
            statement="Water boils at 100C.",
            entities=["Water"],
            keywords=["boils"],
            verdict="VERIFIED",
            confidence=0.95,
            citations=[],
        )
        self.assertIsInstance(claim, bridge_server.FactualClaim)
        self.assertTrue(bridge_server.is_dataclass(claim))
        self.assertEqual(
            bridge_server.asdict(claim)["statement"], "Water boils at 100C."
        )

        policy = bridge_server.BudgetPolicy(calls_limit=10, token_budget=5000)
        self.assertIsInstance(policy, bridge_server.BudgetPolicy)

    def test_lazy_singleton_attribute_read_write_delete_and_patch_object(self) -> None:
        # Read attribute on _agent_executor
        self.assertEqual(bridge_server._agent_executor._max_workers, 4)

        # Read/write attribute on _chat_job_manager
        orig_dir = bridge_server._chat_job_manager.sessions_dir
        with tempfile.TemporaryDirectory() as td:
            try:
                bridge_server._chat_job_manager.sessions_dir = Path(td)
                self.assertEqual(bridge_server._chat_job_manager.sessions_dir, Path(td))
            finally:
                bridge_server._chat_job_manager.sessions_dir = orig_dir
        self.assertEqual(bridge_server._chat_job_manager.sessions_dir, orig_dir)

        # patch.object on lazy singleton method restores cleanly
        orig_snap_fn = bridge_server._office_control.snapshot
        with patch.object(
            bridge_server._office_control, "snapshot", return_value={"mocked": True}
        ) as m_snap:
            self.assertEqual(bridge_server._office_control.snapshot(), {"mocked": True})
            m_snap.assert_called_once()
        self.assertEqual(
            bridge_server._office_control.snapshot.__func__, orig_snap_fn.__func__
        )

        # patch.object on lazy module function restores cleanly
        orig_validate = bridge_server.net_guard.validate_url
        with patch.object(
            bridge_server.net_guard, "validate_url", return_value="93.184.216.34"
        ) as m_val:
            self.assertEqual(
                bridge_server.net_guard.validate_url("https://example.com"),
                "93.184.216.34",
            )
            m_val.assert_called_once()
        self.assertIs(bridge_server.net_guard.validate_url, orig_validate)

    def test_lazy_singleton_proxy_thread_safe_single_construction(self) -> None:
        calls = 0
        calls_lock = threading.Lock()
        barrier = threading.Barrier(8)

        def factory():
            nonlocal calls
            time.sleep(0.01)
            with calls_lock:
                calls += 1
            return {"created_id": calls}

        proxy = bridge_server._LazySingletonProxy(factory)
        results = []

        def worker():
            barrier.wait()
            results.append(proxy._lazy_resolve())

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(calls, 1)
        self.assertEqual(len({id(r) for r in results}), 1)

    def test_json_default_serializes_lazy_symbol_proxies(self) -> None:
        payload = json.dumps(
            {
                "virtual_models": bridge_server.VIRTUAL_MODELS,
                "agency_presets": bridge_server.AGENCY_SPECIALIST_SKILLS,
            },
            default=bridge_server._json_default,
        )
        decoded = json.loads(payload)
        self.assertIn("virtual_models", decoded)
        self.assertIn("agency_presets", decoded)

    def test_lazy_module_proxy_peek_resolved_without_loading(self) -> None:
        loaded_sentinel = SimpleNamespace(marker="loaded")
        loader = MagicMock(return_value=loaded_sentinel)
        proxy = bridge_server._LazyModuleProxy("fake_module", loader=loader)

        self.assertIsNone(proxy._peek_resolved())
        loader.assert_not_called()

        self.assertEqual(proxy.marker, "loaded")
        loader.assert_called_once_with("fake_module")
        self.assertIs(proxy._peek_resolved(), loaded_sentinel)

        singleton_sentinel = SimpleNamespace(wake_waiters=MagicMock())
        factory = MagicMock(return_value=singleton_sentinel)
        singleton_proxy = bridge_server._LazySingletonProxy(factory)
        self.assertIsNone(singleton_proxy._peek_resolved())
        factory.assert_not_called()

        with patch.object(bridge_server, "_runtime_lifecycle_mgr", singleton_proxy):
            bridge_server._wake_runtime_lifecycle_waiters()
            factory.assert_not_called()
            singleton_sentinel.wake_waiters.assert_not_called()

            _ = singleton_proxy._lazy_resolve()
            self.assertIs(singleton_proxy._peek_resolved(), singleton_sentinel)
            bridge_server._wake_runtime_lifecycle_waiters()
            singleton_sentinel.wake_waiters.assert_called_once()

    def test_shutdown_telemetry_skips_unloaded_proxy_and_invokes_when_loaded(
        self,
    ) -> None:
        # 1. Unloaded proxy and not in sys.modules -> loader not called
        loader = MagicMock()
        unloaded_proxy = bridge_server._LazyModuleProxy(
            "memory_optimizer", loader=loader
        )
        with (
            patch.object(bridge_server, "memory_optimizer", unloaded_proxy),
            patch.object(
                bridge_server._runtime_telemetry_broadcaster, "shutdown"
            ) as m_bcast,
            patch.dict(sys.modules, {}, clear=False),
        ):
            sys.modules.pop("research.memory_optimizer", None)
            sys.modules.pop("memory_optimizer", None)
            bridge_server._shutdown_runtime_telemetry_resources()
            m_bcast.assert_called_once_with(wait_timeout=1.0)
            loader.assert_not_called()
            self.assertIsNone(unloaded_proxy._peek_resolved())

        # 2. Resolved _LazyModuleProxy -> invokes shutdown_default_probe_pool(wait=False)
        resolved_shutdown = MagicMock()
        resolved_mod = SimpleNamespace(shutdown_default_probe_pool=resolved_shutdown)
        resolved_proxy = bridge_server._LazyModuleProxy(
            "memory_optimizer", loader=lambda _name: resolved_mod
        )
        _ = resolved_proxy._lazy_resolve()
        with (
            patch.object(bridge_server, "memory_optimizer", resolved_proxy),
            patch.object(bridge_server._runtime_telemetry_broadcaster, "shutdown"),
        ):
            bridge_server._shutdown_runtime_telemetry_resources()
            resolved_shutdown.assert_called_once_with(wait=False)

        # 3. Unloaded proxy but module present in sys.modules -> invokes shutdown
        sys_mod_shutdown = MagicMock()
        sys_mod = SimpleNamespace(shutdown_default_probe_pool=sys_mod_shutdown)
        unloaded_proxy_2 = bridge_server._LazyModuleProxy(
            "memory_optimizer", loader=MagicMock()
        )
        with (
            patch.object(bridge_server, "memory_optimizer", unloaded_proxy_2),
            patch.object(bridge_server._runtime_telemetry_broadcaster, "shutdown"),
            patch.dict(sys.modules, {"research.memory_optimizer": sys_mod}),
        ):
            bridge_server._shutdown_runtime_telemetry_resources()
            sys_mod_shutdown.assert_called_once_with(wait=False)
            self.assertIsNone(unloaded_proxy_2._peek_resolved())

        # 4. Non-proxy test double -> invokes shutdown_default_probe_pool(wait=False)
        double_shutdown = MagicMock()
        test_double = SimpleNamespace(shutdown_default_probe_pool=double_shutdown)
        with (
            patch.object(bridge_server, "memory_optimizer", test_double),
            patch.object(bridge_server._runtime_telemetry_broadcaster, "shutdown"),
        ):
            bridge_server._shutdown_runtime_telemetry_resources()
            double_shutdown.assert_called_once_with(wait=False)


class TestBridgeServerLiveStartup(unittest.TestCase):
    """Verify bridge_server.py --port 0 emits PAI_BRIDGE_READY and serves /api/health and /api/status."""

    def test_cli_startup_readiness_and_endpoints(self) -> None:
        token = "test-lazy-bridge-token-12345"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_home:
            env = os.environ.copy()
            env["PAI_BRIDGE_TOKEN"] = token
            env["PAI_SKIP_PRESET_SEED"] = "1"
            env["PAI_DISABLE_WINREG"] = "1"
            env["PAI_CONFIG_DIR"] = tmp_home
            env["PYTHONUNBUFFERED"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            env["HOME"] = tmp_home
            env["USERPROFILE"] = tmp_home
            env["PYTHONPATH"] = (
                f"{REPO_ROOT}{os.pathsep}{env['PYTHONPATH']}"
                if env.get("PYTHONPATH")
                else str(REPO_ROOT)
            )

            proc = subprocess.Popen(
                [sys.executable, str(BRIDGE_SERVER_PATH), "--port", "0"],
                cwd=str(REPO_ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
            try:
                ready_line = ""
                deadline = time.monotonic() + 30.0
                while time.monotonic() < deadline:
                    line = proc.stdout.readline()
                    if not line:
                        if proc.poll() is not None:
                            break
                        continue
                    if line.startswith("PAI_BRIDGE_READY "):
                        ready_line = line.strip()
                        break

                if not ready_line.startswith("PAI_BRIDGE_READY "):
                    stderr_snippet = ""
                    if proc.poll() is not None and proc.stderr is not None:
                        stderr_snippet = proc.stderr.read()[:1000]
                    self.fail(
                        f"Missing PAI_BRIDGE_READY, got: {ready_line!r} "
                        f"(rc={proc.poll()}, stderr={stderr_snippet!r})"
                    )
                self.assertNotIn(
                    token,
                    ready_line,
                    "Bridge token must never be logged in PAI_BRIDGE_READY",
                )
                marker = json.loads(ready_line[len("PAI_BRIDGE_READY ") :])
                port = int(marker["port"])
                self.assertGreater(port, 0)

                for route in ("/api/health", "/api/status"):
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}{route}",
                        headers={"X-PAI-Token": token},
                    )
                    with urllib.request.urlopen(req, timeout=15) as resp:
                        self.assertEqual(resp.status, 200)
                        body = json.loads(resp.read().decode("utf-8"))
                        self.assertEqual(body.get("status"), "ready")
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                if proc.stdout is not None:
                    proc.stdout.close()
                if proc.stderr is not None:
                    proc.stderr.close()


if __name__ == "__main__":
    unittest.main()
