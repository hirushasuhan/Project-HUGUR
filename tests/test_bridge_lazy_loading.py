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


if __name__ == "__main__":
    unittest.main()
