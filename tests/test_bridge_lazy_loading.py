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
    """Verify cold import laziness, patch replay, and deferred route dispatch."""

    NON_BOOT_BRIDGE_MODULES = (
        "desktop.bridge.models_service",
        "desktop.bridge.presets",
        "desktop.bridge.prompts",
        "desktop.bridge.system_service",
        "desktop.bridge.events",
        "desktop.bridge.chat_jobs",
        "desktop.bridge.chat_pipeline",
        "desktop.bridge.updater",
        "desktop.bridge.openai_local",
        "desktop.bridge.system_titles",
        "desktop.attachment_vault",
        "desktop.platform_ops",
        "desktop.apply_pending_update",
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

    def test_cold_import_and_health_keep_non_boot_bridge_modules_unloaded(self) -> None:
        script = f"""
import json, sys, threading, urllib.request
from http.server import ThreadingHTTPServer
import desktop.bridge_server as bs

non_boot = {list(self.NON_BOOT_BRIDGE_MODULES)!r}
after_import = [m for m in non_boot if m in sys.modules]

srv = ThreadingHTTPServer(("127.0.0.1", 0), bs.PAIBridgeHandler)
port = srv.server_address[1]
t = threading.Thread(target=srv.serve_forever, daemon=True)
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

after_health = [m for m in non_boot if m in sys.modules]
print(json.dumps({{
    "status": status,
    "body": body,
    "after_import": after_import,
    "after_health": after_health,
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
            data["after_import"],
            [],
            f"Non-boot bridge modules loaded on cold import: {data['after_import']}",
        )
        self.assertEqual(
            data["after_health"],
            [],
            f"Non-boot bridge modules loaded during /api/health: {data['after_health']}",
        )

    def test_patch_propagation_replays_onto_lazy_module_loaded_later(self) -> None:
        script = """
import json, sys
from unittest.mock import patch
import desktop.bridge_server as bs

loaded_before_patch = "desktop.bridge.prompts" in sys.modules

# Direct assignment before lazy module loads should record patch without loading
bs.normalize_prompt_command = lambda cmd: f"patched:{cmd}"
loaded_after_assign = "desktop.bridge.prompts" in sys.modules

# Loading the lazy module via the bridge package replays active patches onto it
prompts_mod = bs.prompts
replayed_result = bs.normalize_prompt_command("hello")
module_dict_result = prompts_mod.normalize_prompt_command("world")

# Clean up via delattr restores original symbol
del bs.normalize_prompt_command
restored_result = bs.normalize_prompt_command("/Hello")

# Standard patch.object on an unloaded lazy module works and restores cleanly
with patch.object(bs, "PAI_CURRENT_VERSION", "9.9.9-test"):
    patched_ver = bs.PAI_CURRENT_VERSION
    import desktop.bridge.chat_pipeline as cp
    cp_ver = cp.PAI_CURRENT_VERSION
restored_ver = bs.PAI_CURRENT_VERSION

print(json.dumps({
    "loaded_before_patch": loaded_before_patch,
    "loaded_after_assign": loaded_after_assign,
    "replayed_result": replayed_result,
    "module_dict_result": module_dict_result,
    "restored_result": restored_result,
    "patched_ver": patched_ver,
    "cp_ver": cp_ver,
    "restored_ver_not_patched": restored_ver != "9.9.9-test",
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
        self.assertFalse(data["loaded_before_patch"])
        self.assertFalse(data["loaded_after_assign"])
        self.assertEqual(data["replayed_result"], "patched:hello")
        self.assertEqual(data["module_dict_result"], "patched:world")
        self.assertEqual(data["restored_result"], "/hello")
        self.assertEqual(data["patched_ver"], "9.9.9-test")
        self.assertEqual(data["cp_ver"], "9.9.9-test")
        self.assertTrue(data["restored_ver_not_patched"])

    def test_lazy_route_dispatch_loads_only_requested_namespace_and_preserves_security(
        self,
    ) -> None:
        script = """
import json, sys, threading, urllib.error, urllib.request
from http.server import ThreadingHTTPServer
import desktop.bridge_server as bs

srv = ThreadingHTTPServer(("127.0.0.1", 0), bs.PAIBridgeHandler)
port = srv.server_address[1]
t = threading.Thread(target=srv.serve_forever, daemon=True)
t.start()
try:
    # 1. Invalid Origin must be rejected 403 BEFORE loading the route module
    bad_origin_req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/prompts",
        headers={"Origin": "http://evil.example", "X-PAI-Token": bs.PAI_BRIDGE_TOKEN},
    )
    try:
        urllib.request.urlopen(bad_origin_req, timeout=10)
        bad_origin_status = 200
    except urllib.error.HTTPError as exc:
        bad_origin_status = exc.code
    presets_loaded_after_bad_origin = "desktop.bridge.routes.presets" in sys.modules

    # 2. Missing bearer token must be rejected 403
    no_tok_req = urllib.request.Request(f"http://127.0.0.1:{port}/api/prompts")
    try:
        urllib.request.urlopen(no_tok_req, timeout=10)
        no_tok_status = 200
    except urllib.error.HTTPError as exc:
        no_tok_status = exc.code

    # 3. Valid request loads only the presets route namespace
    ok_req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/prompts",
        headers={"X-PAI-Token": bs.PAI_BRIDGE_TOKEN},
    )
    with urllib.request.urlopen(ok_req, timeout=10) as resp:
        ok_status = resp.status
finally:
    srv.shutdown()
    srv.server_close()

presets_route_loaded = "desktop.bridge.routes.presets" in sys.modules
unrelated_routes = [
    m for m in (
        "desktop.bridge.routes.chat",
        "desktop.bridge.routes.update",
        "desktop.bridge.routes.mcp",
        "desktop.bridge.chat_pipeline",
        "desktop.bridge.updater",
    )
    if m in sys.modules
]
print(json.dumps({
    "bad_origin_status": bad_origin_status,
    "presets_loaded_after_bad_origin": presets_loaded_after_bad_origin,
    "no_tok_status": no_tok_status,
    "ok_status": ok_status,
    "presets_route_loaded": presets_route_loaded,
    "unrelated_routes": unrelated_routes,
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
        self.assertEqual(data["bad_origin_status"], 403)
        self.assertFalse(data["presets_loaded_after_bad_origin"])
        self.assertEqual(data["no_tok_status"], 403)
        self.assertEqual(data["ok_status"], 200)
        self.assertTrue(data["presets_route_loaded"])
        self.assertEqual(data["unrelated_routes"], [])

    def test_lazy_webbrowser_export_remains_unloaded_at_boot_and_patchable(
        self,
    ) -> None:
        script = """
import json, sys
from unittest.mock import patch
import desktop.bridge_server as bs

loaded_at_boot = "webbrowser" in sys.modules
in_dir = "webbrowser" in dir(bs)
wb = bs.webbrowser
import webbrowser as real_wb
same_module = wb is real_wb
with patch.object(bs.webbrowser, "open", return_value="patched") as mock_open:
    patched_ret = real_wb.open("https://example.com")
    called = mock_open.called

print(json.dumps({
    "loaded_at_boot": loaded_at_boot,
    "in_dir": in_dir,
    "same_module": same_module,
    "patched_ret": patched_ret,
    "called": called,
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
        self.assertFalse(data["loaded_at_boot"])
        self.assertTrue(data["in_dir"])
        self.assertTrue(data["same_module"])
        self.assertEqual(data["patched_ret"], "patched")
        self.assertTrue(data["called"])

    def test_lazy_module_importing_already_patched_sibling_restores_original(
        self,
    ) -> None:
        script = """
import json, sys
from unittest.mock import MagicMock, patch
import desktop.bridge as bridge_pkg
import desktop.bridge_server as bs

models_mod = bridge_pkg.load_domain_module("models_service")
orig_fn = models_mod.load_projects_data
sibling_loaded_before = "desktop.bridge.system_titles" in sys.modules

sentinel_mock = MagicMock(return_value={"active_project": "", "projects": []})
with patch.object(bs, "load_projects_data", sentinel_mock):
    sibling_mod = bridge_pkg.load_domain_module("system_titles")
    patched_in_models = models_mod.load_projects_data is sentinel_mock
    patched_in_sibling = sibling_mod.load_projects_data is sentinel_mock

restored_in_models = models_mod.load_projects_data is orig_fn
restored_in_sibling = sibling_mod.load_projects_data is orig_fn

print(json.dumps({
    "sibling_loaded_before": sibling_loaded_before,
    "patched_in_models": patched_in_models,
    "patched_in_sibling": patched_in_sibling,
    "restored_in_models": restored_in_models,
    "restored_in_sibling": restored_in_sibling,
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
        self.assertFalse(data["sibling_loaded_before"])
        self.assertTrue(data["patched_in_models"])
        self.assertTrue(data["patched_in_sibling"])
        self.assertTrue(data["restored_in_models"])
        self.assertTrue(data["restored_in_sibling"])

    def test_lazy_module_importing_patched_proxy_recovers_original(self) -> None:
        from desktop import bridge as bridge_pkg

        patched = object()
        self.assertIs(
            bridge_pkg._resolve_unpatched_original("is_internet_enabled", patched, []),
            bridge_pkg.lazy.is_internet_enabled,
        )

    def test_all_lazy_module_exports_resolve_on_owning_module(self) -> None:
        script = """
import json
import desktop.bridge as bridge_pkg
import desktop.bridge_server as bs

missing = []
for mod_name, symbols in bridge_pkg._LAZY_MODULE_EXPORTS.items():
    mod = bridge_pkg.load_domain_module(mod_name)
    for sym in symbols:
        if not hasattr(mod, sym):
            missing.append([mod_name, sym])

max_status_sse = bs._MAX_STATUS_SSE_CLIENTS
print(json.dumps({
    "missing": missing,
    "max_status_sse": max_status_sse,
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
        self.assertEqual(data["missing"], [])
        self.assertIsInstance(data["max_status_sse"], int)
        self.assertGreater(data["max_status_sse"], 0)


if __name__ == "__main__":
    unittest.main()
