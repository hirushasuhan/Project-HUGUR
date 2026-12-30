"""Regression tests for lazy bridge package loading and deferred route dispatch."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestBridgeLazyLoading(unittest.TestCase):
    """Verify non-boot bridge domain, route, and leaf modules stay unloaded at boot."""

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

    def test_lazy_webbrowser_and_handler_autospec_patch(self) -> None:
        script = """
import json, sys, unittest.mock as mock
import desktop.bridge_server as bs

webbrowser_unloaded_at_boot = "webbrowser" not in sys.modules
chat_pipeline_unloaded_at_boot = "desktop.bridge.chat_pipeline" not in sys.modules

wb = bs.webbrowser
import webbrowser as stdlib_wb
wb_matches = wb is stdlib_wb

called = []
with mock.patch.object(
    bs.PAIBridgeHandler,
    "_execute_chat_pipeline_sync",
    autospec=True,
    side_effect=lambda _self, req, task_id=None: (called.append((req, task_id)) or {"ok": True}),
) as patched:
    is_callable_mock = callable(patched)
    dummy = object.__new__(bs.PAIBridgeHandler)
    res = dummy._execute_chat_pipeline_sync({"prompt": "hi"}, task_id="t1")

restored_callable = callable(getattr(bs.PAIBridgeHandler, "_execute_chat_pipeline_sync"))
print(json.dumps({
    "webbrowser_unloaded_at_boot": webbrowser_unloaded_at_boot,
    "chat_pipeline_unloaded_at_boot": chat_pipeline_unloaded_at_boot,
    "wb_matches": wb_matches,
    "is_callable_mock": is_callable_mock,
    "res": res,
    "called_len": len(called),
    "restored_callable": restored_callable,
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
        self.assertTrue(data["webbrowser_unloaded_at_boot"])
        self.assertTrue(data["chat_pipeline_unloaded_at_boot"])
        self.assertTrue(data["wb_matches"])
        self.assertTrue(data["is_callable_mock"])
        self.assertEqual(data["res"], {"ok": True})
        self.assertEqual(data["called_len"], 1)
        self.assertTrue(data["restored_callable"])

    def test_lazy_module_exports_map_matches_owning_modules(self) -> None:
        script = """
import importlib, json
import desktop.bridge as bridge_pkg
from desktop.bridge_server import _MAX_STATUS_SSE_CLIENTS

platform_conditional = {"_installed_root"}
mismatches = []
for mod_name, symbols in bridge_pkg._LAZY_MODULE_EXPORTS.items():
    mod = importlib.import_module(f"desktop.bridge.{mod_name}")
    for sym in symbols:
        if sym in platform_conditional:
            continue
        if not hasattr(mod, sym):
            mismatches.append(f"{mod_name}.{sym}")

import desktop.bridge.events as events_mod
print(json.dumps({
    "mismatches": mismatches,
    "max_status_sse_clients": _MAX_STATUS_SSE_CLIENTS,
    "matches_events": _MAX_STATUS_SSE_CLIENTS == events_mod._MAX_STATUS_SSE_CLIENTS,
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
        self.assertEqual(
            data["mismatches"],
            [],
            f"Stale or misrouted symbols in _LAZY_MODULE_EXPORTS: {data['mismatches']}",
        )
        self.assertTrue(data["matches_events"])
        self.assertIsInstance(data["max_status_sse_clients"], int)


if __name__ == "__main__":
    unittest.main()
