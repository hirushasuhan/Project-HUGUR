"""Parity and regression tests for Milestone M1 (FINDING-16 & FINDING-17).

Verifies:
1. Canonical layout consolidation in ``desktop/`` and ``desktop/ui/`` with
   ``research/desktop/`` and top-level ``desktop/`` UI duplicates removed.
2. Minimal forwarding shims in ``research/desktop_launcher.py`` and
   ``research/apply_pending_update.py`` (AST bounds, sys.path safety,
   flat-install fallback, and negative control on missing targets).
3. ``desktop/bridge_server.py`` ``ui/``-first static asset and ``VERSION``
   resolution with flat-install fallback over live HTTP.
4. ``FINDING-17`` symbol fix in ``_handle_antigravity_run`` resolving
   ``run_antigravity_continuous_task`` (and absence of broken symbol).
"""

from __future__ import annotations

import ast
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

try:
    from research.tests._desktop_sources import (
        get_combined_ui_js_path,
        read_desktop_bridge_py,
        read_desktop_ui_js,
    )
except ImportError:
    try:
        from tests._desktop_sources import (
            get_combined_ui_js_path,
            read_desktop_bridge_py,
            read_desktop_ui_js,
        )
    except ImportError:
        from _desktop_sources import (
            get_combined_ui_js_path,
            read_desktop_bridge_py,
            read_desktop_ui_js,
        )
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

try:
    import _bootstrap  # noqa: F401
except ImportError:
    pass

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import desktop.bridge_server as bridge_server  # noqa: E402
from desktop.bridge_server import PAIBridgeHandler, _resolve_ui_dir, get_pai_version  # noqa: E402
from research import antigravity_driver  # noqa: E402


class TestCanonicalLayout(unittest.TestCase):
    """Verify duplicate mirrors and top-level UI copies are removed (FINDING-16)."""

    def test_research_desktop_mirror_removed(self):
        self.assertFalse((REPO_ROOT / "research" / "desktop").exists())

    def test_top_level_desktop_ui_duplicates_removed(self):
        for fname in ("app.js", "index.html", "style.css", "manifest.json", "VERSION"):
            self.assertFalse(
                (REPO_ROOT / "desktop" / fname).exists(),
                f"Stale duplicate desktop/{fname} should be removed",
            )

    def test_canonical_desktop_and_ui_files_exist(self):
        expected = [
            REPO_ROOT / "desktop" / "bridge_server.py",
            REPO_ROOT / "desktop" / "desktop_launcher.py",
            REPO_ROOT / "desktop" / "apply_pending_update.py",
            REPO_ROOT / "desktop" / "launch_desktop.bat",
            REPO_ROOT / "desktop" / "ui" / "index.html",
            REPO_ROOT / "desktop" / "ui" / "app.js",
            REPO_ROOT / "desktop" / "ui" / "style.css",
            REPO_ROOT / "desktop" / "ui" / "manifest.json",
            REPO_ROOT / "desktop" / "ui" / "VERSION",
            REPO_ROOT / "desktop" / "ui" / "assets" / "pai.ico",
            REPO_ROOT / "desktop" / "ui" / "assets" / "pai-logo-512.png",
        ]
        for path in expected:
            self.assertTrue(path.is_file(), f"Missing canonical file: {path}")

    def test_no_stale_research_desktop_references_in_callers(self):
        callers = [
            REPO_ROOT / "desktop" / "bridge_server.py",
            REPO_ROOT / "desktop" / "desktop_launcher.py",
            REPO_ROOT / "desktop" / "apply_pending_update.py",
            REPO_ROOT / "desktop" / "src-tauri" / "src" / "main.rs",
            REPO_ROOT / "research" / "pai.py",
            REPO_ROOT / "research" / "shell.py",
            REPO_ROOT / "tools" / "package_release.py",
            REPO_ROOT / "tools" / "update_installed_desktop_pai.py",
            REPO_ROOT / "tools" / "create_desktop_shortcut.py",
        ]
        stale_pattern = re.compile(r"research[./\\]desktop(?![_a-zA-Z0-9])")
        for fpath in callers:
            text = fpath.read_text(encoding="utf-8")
            match = stale_pattern.search(text)
            self.assertIsNone(
                match,
                f"Stale reference {match.group(0)!r} found in {fpath.relative_to(REPO_ROOT)}"
                if match
                else "",
            )


class TestForwardingShims(unittest.TestCase):
    """Verify research/desktop_launcher.py and research/apply_pending_update.py shims."""

    def test_shims_are_minimal_without_duplicated_logic(self):
        for shim_name in ("desktop_launcher.py", "apply_pending_update.py"):
            shim_path = RESEARCH_DIR / shim_name
            self.assertTrue(shim_path.is_file(), f"Missing shim: {shim_path}")
            source = shim_path.read_text(encoding="utf-8")
            lines = source.splitlines()
            self.assertLessEqual(
                len(lines), 60, f"Shim {shim_name} exceeded 60 lines ({len(lines)})"
            )

            tree = ast.parse(source, filename=shim_name)
            defs = [
                n
                for n in ast.walk(tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            ]
            self.assertEqual(
                defs,
                [],
                f"Shim {shim_name} must not duplicate function/class definitions",
            )
            for forbidden in ("ctypes", "ThreadingHTTPServer", "zipfile", "taskkill"):
                self.assertNotIn(
                    forbidden, source, f"Shim {shim_name} contains {forbidden!r}"
                )

    def _run_py(
        self, code: str, cwd: Path, env_overrides: dict | None = None
    ) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        if env_overrides:
            env.update(env_overrides)
        return subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def test_desktop_launcher_shim_reexports_from_repo_and_research_syspath(self):
        code_repo = (
            "import desktop.desktop_launcher as c, research.desktop_launcher as s\n"
            "names = ['BRIDGE_URL', 'kill_stale_port_8765', 'is_bridge_server_running', "
            "'start_bridge_server', 'find_native_desktop_executable', "
            "'find_browser_app_executable', 'launch_desktop_app']\n"
            "for n in names:\n"
            "    assert getattr(s, n) is getattr(c, n), n\n"
            "print('OK')\n"
        )
        res_repo = self._run_py(code_repo, cwd=REPO_ROOT)
        self.assertEqual(res_repo.returncode, 0, res_repo.stderr)
        self.assertIn("OK", res_repo.stdout)

        code_research = (
            "import sys\n"
            "from pathlib import Path\n"
            f"repo = Path({str(REPO_ROOT)!r}).resolve()\n"
            "sys.path[:] = [p for p in sys.path if Path(p or '.').resolve() != repo]\n"
            "import desktop_launcher as s\n"
            "assert s.launch_desktop_app.__module__ == 'desktop.desktop_launcher', s.launch_desktop_app.__module__\n"
            "print('OK')\n"
        )
        res_research = self._run_py(code_research, cwd=RESEARCH_DIR)
        self.assertEqual(res_research.returncode, 0, res_research.stderr)
        self.assertIn("OK", res_research.stdout)

    def test_apply_pending_update_shim_reexports_from_repo_and_research_syspath(self):
        code_repo = (
            "import desktop.apply_pending_update as c, research.apply_pending_update as s\n"
            "for n in ('get_pai_install_dir', 'check_and_apply_pending', 'apply_and_restart'):\n"
            "    assert getattr(s, n) is getattr(c, n), n\n"
            "print('OK')\n"
        )
        res_repo = self._run_py(code_repo, cwd=REPO_ROOT)
        self.assertEqual(res_repo.returncode, 0, res_repo.stderr)
        self.assertIn("OK", res_repo.stdout)

        code_research = (
            "import sys\n"
            "from pathlib import Path\n"
            f"repo = Path({str(REPO_ROOT)!r}).resolve()\n"
            "sys.path[:] = [p for p in sys.path if Path(p or '.').resolve() != repo]\n"
            "import apply_pending_update as s\n"
            "assert s.check_and_apply_pending.__module__ == 'desktop.apply_pending_update', s.check_and_apply_pending.__module__\n"
            "print('OK')\n"
        )
        res_research = self._run_py(code_research, cwd=RESEARCH_DIR)
        self.assertEqual(res_research.returncode, 0, res_research.stderr)
        self.assertIn("OK", res_research.stdout)

    def test_shims_flat_install_fallback_and_negative_control(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            res_dir = root / "research"
            res_dir.mkdir(parents=True)
            shutil.copy2(
                RESEARCH_DIR / "desktop_launcher.py", res_dir / "desktop_launcher.py"
            )

            # Negative control: without desktop/ or flat desktop_launcher.py, import must fail
            env = os.environ.copy()
            env.pop("PYTHONPATH", None)
            neg = subprocess.run(
                [sys.executable, "-c", "import desktop_launcher"],
                cwd=str(res_dir),
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertNotEqual(neg.returncode, 0)

            # Positive flat-install fallback: root/desktop_launcher.py present (no desktop/ pkg)
            (root / "desktop_launcher.py").write_text(
                "BRIDGE_URL = 'http://127.0.0.1:8765'\n"
                "def kill_stale_port_8765(): pass\n"
                "def is_bridge_server_running(): return False\n"
                "def start_bridge_server(): return (False, None)\n"
                "def find_native_desktop_executable(): return None\n"
                "def find_browser_app_executable(): return None\n"
                "def launch_desktop_app(wait_for_exit=False): return (True, 'flat-ok')\n",
                encoding="utf-8",
            )
            pos = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import desktop_launcher; ok, m = desktop_launcher.launch_desktop_app(); assert ok and m == 'flat-ok'; print('FLAT_OK')",
                ],
                cwd=str(res_dir),
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(pos.returncode, 0, pos.stderr)
            self.assertIn("FLAT_OK", pos.stdout)

    def test_apply_pending_update_main_entrypoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env.pop("PYTHONPATH", None)
            env["LOCALAPPDATA"] = tmp
            res = subprocess.run(
                [sys.executable, "-m", "research.apply_pending_update"],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stderr)


class TestBridgeStaticUIResolution(unittest.TestCase):
    """Verify ui/-first static asset and VERSION resolution with flat fallback."""

    def test_resolve_ui_dir_prefers_ui_subdir_and_falls_back_to_flat_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # Case 1: flat layout (no ui/)
            (base / "index.html").write_text("FLAT_DIR", encoding="utf-8")
            self.assertEqual(_resolve_ui_dir(base), base)

            # Case 2: ui/ present alongside flat index.html -> prefers ui/
            ui_dir = base / "ui"
            ui_dir.mkdir()
            (ui_dir / "index.html").write_text("UI_DIR", encoding="utf-8")
            self.assertEqual(_resolve_ui_dir(base), ui_dir)

    def test_live_http_serves_ui_subdir_and_flat_fallback(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), PAIBridgeHandler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))

        # 1. Canonical repo ui/ serving
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(
                resp.read(), (REPO_ROOT / "desktop" / "ui" / "index.html").read_bytes()
            )

        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/app.js", timeout=5
        ) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(
                resp.read(), (REPO_ROOT / "desktop" / "ui" / "app.js").read_bytes()
            )

        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/poller.js", timeout=5
        ) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(
                resp.read(), (REPO_ROOT / "desktop" / "ui" / "poller.js").read_bytes()
            )

        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/sse_stream.js", timeout=5
        ) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(
                resp.read(),
                (REPO_ROOT / "desktop" / "ui" / "sse_stream.js").read_bytes(),
            )

        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/keyboard_menu_helper.js", timeout=5
        ) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(
                resp.read(),
                (REPO_ROOT / "desktop" / "ui" / "keyboard_menu_helper.js").read_bytes(),
            )

        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/manifest.json", timeout=5
        ) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(
                resp.read(),
                (REPO_ROOT / "desktop" / "ui" / "manifest.json").read_bytes(),
            )

        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/favicon.ico", timeout=5
        ) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(
                resp.read(),
                (REPO_ROOT / "desktop" / "ui" / "assets" / "hugur.ico").read_bytes(),
            )

        # Negative control: nonexistent static asset must return 404
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(
                f"http://127.0.0.1:{port}/assets/does_not_exist.png", timeout=5
            )
        self.assertEqual(ctx.exception.code, 404)
        ctx.exception.close()

        # 2. Flat install layout fallback
        with tempfile.TemporaryDirectory() as tmp:
            flat_dir = Path(tmp)
            (flat_dir / "index.html").write_text("FLAT_INDEX", encoding="utf-8")
            (flat_dir / "app.js").write_text("// FLAT_JS", encoding="utf-8")
            (flat_dir / "style.css").write_text("/* FLAT_CSS */", encoding="utf-8")
            (flat_dir / "manifest.json").write_text('{"name":"flat"}', encoding="utf-8")
            (flat_dir / "assets").mkdir()
            (flat_dir / "assets" / "pai.ico").write_bytes(b"ICO_FLAT")

            with patch.object(
                bridge_server, "__file__", str(flat_dir / "bridge_server.py")
            ):
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/", timeout=5
                ) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.read(), b"FLAT_INDEX")
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/app.js", timeout=5
                ) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.read(), b"// FLAT_JS")
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/favicon.ico", timeout=5
                ) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.read(), b"ICO_FLAT")

    def test_get_pai_version_reads_ui_version(self):
        expected_v = (
            (REPO_ROOT / "desktop" / "ui" / "VERSION")
            .read_text(encoding="utf-8")
            .strip()
        )
        with patch.dict(os.environ, {"LOCALAPPDATA": ""}):
            self.assertEqual(get_pai_version(), expected_v)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            (tmp_dir / "VERSION").write_text("9.0.0-flat", encoding="utf-8")
            (tmp_dir / "ui").mkdir()
            (tmp_dir / "ui" / "VERSION").write_text("9.1.0-ui", encoding="utf-8")
            with patch.dict(os.environ, {"LOCALAPPDATA": ""}):
                with patch.object(
                    bridge_server, "__file__", str(tmp_dir / "bridge_server.py")
                ):
                    self.assertEqual(get_pai_version(), "9.1.0-ui")


class TestAntigravityRunSymbol(unittest.TestCase):
    """Verify FINDING-17 fix in _handle_antigravity_run."""

    def test_bridge_does_not_reference_broken_symbol(self):
        bridge_text = read_desktop_bridge_py()
        self.assertNotIn("run_antigravity_continuous_agent", bridge_text)
        self.assertIn("run_antigravity_continuous_task", bridge_text)

    def test_negative_broken_symbol_absent_in_driver(self):
        self.assertFalse(
            hasattr(antigravity_driver, "run_antigravity_continuous_agent")
        )
        self.assertTrue(
            callable(
                getattr(antigravity_driver, "run_antigravity_continuous_task", None)
            )
        )

    def test_handle_antigravity_run_non_team_calls_continuous_task(self):
        handler = PAIBridgeHandler.__new__(PAIBridgeHandler)
        handler.wfile = io.BytesIO()
        handler.headers = {}
        sent = []
        handler._send_json = lambda data, status=200: sent.append((status, data))

        # Negative control: empty task returns 400 and does not call driver
        with patch(
            "research.antigravity_driver.run_antigravity_continuous_task"
        ) as mock_neg:
            handler._handle_antigravity_run({"task": "   ", "use_team": False})
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0][0], 400)
            mock_neg.assert_not_called()

        sent.clear()
        called = threading.Event()

        def _fake_task(*args, **kwargs):
            called.set()
            return (True, "ok")

        with (
            patch("desktop.bridge_server.ensure_ollama_server"),
            patch("desktop.bridge_server.append_log"),
            patch(
                "research.antigravity_driver.run_antigravity_continuous_task",
                side_effect=_fake_task,
            ) as mock_task,
        ):
            handler._handle_antigravity_run(
                {"task": "Build a demo app", "use_team": False, "confirm": True}
            )
            self.assertTrue(
                called.wait(timeout=3.0),
                "Background task did not invoke run_antigravity_continuous_task",
            )

        mock_task.assert_called_once_with(
            "Build a demo app",
            max_turns=6,
            open_browser=True,
            base_dir=None,
        )
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], 200)
        self.assertTrue(sent[0][1].get("success"))

    def test_handle_antigravity_run_requires_explicit_boolean_confirm(self):
        """Negative control: omitted, falsy, or non-boolean confirm must return 403 fail-closed."""
        invalid_payloads = [
            {"task": "Build a demo app", "use_team": False},
            {"task": "Build a demo app", "use_team": False, "confirm": False},
            {"task": "Build a demo app", "use_team": False, "confirm": None},
            {"task": "Build a demo app", "use_team": False, "confirm": ""},
            {"task": "Build a demo app", "use_team": False, "confirm": "true"},
            {"task": "Build a demo app", "use_team": False, "confirm": "false"},
            {"task": "Build a demo app", "use_team": False, "confirm": 1},
            {"task": "Build a demo app", "use_team": False, "confirm": 0},
        ]
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                handler = PAIBridgeHandler.__new__(PAIBridgeHandler)
                handler.wfile = io.BytesIO()
                handler.headers = {}
                sent = []
                handler._send_json = lambda data, status=200, _sent=sent: _sent.append(
                    (status, data)
                )

                with (
                    patch("desktop.bridge_server.ensure_ollama_server") as mock_ollama,
                    patch.object(
                        bridge_server._agent_executor, "submit"
                    ) as mock_submit,
                    patch(
                        "research.antigravity_driver.run_antigravity_continuous_task"
                    ) as mock_task,
                ):
                    handler._handle_antigravity_run(payload)

                self.assertEqual(len(sent), 1)
                self.assertEqual(sent[0][0], 403)
                self.assertIn("confirm: true", sent[0][1].get("error", ""))
                mock_ollama.assert_not_called()
                mock_submit.assert_not_called()
                mock_task.assert_not_called()


class TestDesktopModelClassifierParity(unittest.TestCase):
    """Verify unified classifyModelTier, getModelCategoryBadge, and classifyModelStrategy in desktop/ui/app.js."""

    def test_classifier_uses_single_shared_helper_without_duplicate_heuristics(self):
        app_js = read_desktop_ui_js()
        self.assertIn("const MODEL_TIER_KEYWORDS = {", app_js)
        self.assertIn("const MODEL_TIER_BADGES = {", app_js)
        self.assertIn("const MODEL_TIER_STRATEGY = {", app_js)
        self.assertIn("function classifyModelTier(modelName)", app_js)

        strat_start = app_js.index("function classifyModelStrategy(modelName)")
        strat_end = app_js.index("\n}\n", strat_start) + 3
        strat_body = app_js[strat_start:strat_end]
        self.assertIn("classifyModelTier(modelName)", strat_body)
        self.assertIn("MODEL_TIER_STRATEGY", strat_body)
        self.assertNotIn("flash-lite", strat_body)
        self.assertNotIn("deepseek", strat_body)

    def test_classifier_runtime_parity_and_negative_controls(self):
        node_bin = shutil.which("node")
        if not node_bin:
            return
        script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const src = fs.readFileSync(process.env.APP_JS, "utf8").replace(/\r\n/g, "\n");
const start1 = src.indexOf("const MODEL_TIER_KEYWORDS = {");
const end1 = src.indexOf("function updateTriggerLabel(");
const start2 = src.indexOf("function classifyModelStrategy(");
const close2 = start2 !== -1 ? src.indexOf("\n}\n", start2) : -1;
const end2 = close2 !== -1 ? close2 + 3 : -1;
assert(start1 !== -1 && end1 > start1, "tier block not found");
assert(start2 !== -1 && end2 > start2, "strategy block not found");

const sandbox = {};
vm.runInNewContext(src.slice(start1, end1) + "\n" + src.slice(start2, end2), sandbox);
const { classifyModelTier, getModelCategoryBadge, classifyModelStrategy } = sandbox;

const aliases = [
  ["", "auto"],
  [null, "auto"],
  [undefined, "auto"],
  ["auto", "auto"],
  ["AUTO", "auto"],
  ["pai-auto", "auto"],
  ["auto:fast", "auto:fast"],
  ["fast", "auto:fast"],
  ["AUTO:FAST", "auto:fast"],
  ["auto:smart", "auto:smart"],
  ["smart", "auto:smart"],
  ["fusion", "fusion"],
  ["auto:fusion", "fusion"],
];
for (const [input, expected] of aliases) {
  assert.strictEqual(classifyModelStrategy(input), expected, `alias ${input}`);
}

const cases = [
  ["deepseek-r1", "reasoning", "Reasoning", "reasoning", "auto:smart"],
  ["DeepSeek-R1-Distill-Qwen-1.5B", "reasoning", "Reasoning", "reasoning", "auto:smart"],
  ["o1", "reasoning", "Reasoning", "reasoning", "auto:smart"],
  ["o1-mini", "reasoning", "Reasoning", "reasoning", "auto:smart"],
  ["o3-mini", "reasoning", "Reasoning", "reasoning", "auto:smart"],
  ["qwq-32b", "reasoning", "Reasoning", "reasoning", "auto:smart"],
  ["bonsai-7b", "reasoning", "Reasoning", "reasoning", "auto:smart"],
  ["ternary-1.5b", "reasoning", "Reasoning", "reasoning", "auto:smart"],
  ["claude-3.7-sonnet-thinking", "reasoning", "Reasoning", "reasoning", "auto:smart"],
  ["deepseek-reasoner", "reasoning", "Reasoning", "reasoning", "auto:smart"],
  ["qwen2.5-coder-1.5b", "code", "Code", "code", "auto:smart"],
  ["Qwen2.5-Coder-7B", "code", "Code", "code", "auto:smart"],
  ["starcoder2-15b", "code", "Code", "code", "auto:smart"],
  ["codellama-7b", "code", "Code", "code", "auto:smart"],
  ["decode-v1", "general", "General", "general", "auto"],
  ["deepseek-v3", "pro", "Pro", "pro", "auto:smart"],
  ["gemini-1.5-pro", "pro", "Pro", "pro", "auto:smart"],
  ["claude-3.5-sonnet", "pro", "Pro", "pro", "auto:smart"],
  ["claude-3-opus", "pro", "Pro", "pro", "auto:smart"],
  ["llama-3.3-70b", "pro", "Pro", "pro", "auto:smart"],
  ["llama-3.1-405b", "pro", "Pro", "pro", "auto:smart"],
  ["mistral-large", "pro", "Pro", "pro", "auto:smart"],
  ["hydrogen", "pro", "Pro", "pro", "auto:smart"],
  ["carbon", "pro", "Pro", "pro", "auto:smart"],
  ["gemini-ultra", "pro", "Pro", "pro", "auto:smart"],
  ["gemini-2.5-flash-lite", "fast", "Fast", "fast", "auto:fast"],
  ["gpt-4o-mini", "fast", "Fast", "fast", "auto:fast"],
  ["claude-3.5-haiku", "fast", "Fast", "fast", "auto:fast"],
  ["llama-3.2-1b", "fast", "Fast", "fast", "auto:fast"],
  ["qwen2.5-1.5b", "fast", "Fast", "fast", "auto:fast"],
  ["gemma-2b", "fast", "Fast", "fast", "auto:fast"],
  ["gemma-3n-e2b", "fast", "Fast", "fast", "auto:fast"],
  ["tinyllama", "fast", "Fast", "fast", "auto:fast"],
  ["phi-nano", "fast", "Fast", "fast", "auto:fast"],
  ["llama-3.1-8b-instant", "fast", "Fast", "fast", "auto:fast"],
  ["gemini", "general", "General", "general", "auto"],
  ["gemini-2.0-flash", "balanced", "Balanced", "balanced", "auto"],
  ["llama-3.1-8b", "balanced", "Balanced", "balanced", "auto"],
  ["qwen2.5-14b", "balanced", "Balanced", "balanced", "auto"],
  ["gemma-2-27b", "balanced", "Balanced", "balanced", "auto"],
  ["qwen2.5-7b", "balanced", "Balanced", "balanced", "auto"],
  ["gpt-3.5-turbo", "balanced", "Balanced", "balanced", "auto"],
  ["llama-3-versatile", "balanced", "Balanced", "balanced", "auto"],
  ["balanced-model", "balanced", "Balanced", "balanced", "auto"],
  ["", "general", "General", "general", "auto"],
  [null, "general", "General", "general", "auto"],
  [undefined, "general", "General", "general", "auto"],
  ["unknown-model", "general", "General", "general", "auto"],
];

for (const [name, tier, label, cssClass, strategy] of cases) {
  assert.strictEqual(classifyModelTier(name), tier, `tier ${name}`);
  const b = getModelCategoryBadge(name);
  assert.strictEqual(b.label, label, `badge.label ${name}`);
  assert.strictEqual(b.cssClass, cssClass, `badge.cssClass ${name}`);
  assert.strictEqual(classifyModelStrategy(name), strategy, `strategy ${name}`);
}

const b1 = getModelCategoryBadge("o1");
b1.label = "MUTATED";
assert.strictEqual(getModelCategoryBadge("o1").label, "Reasoning");
console.log("OK");
"""
        env = os.environ.copy()
        env["APP_JS"] = str(get_combined_ui_js_path())
        proc = subprocess.run(
            [node_bin, "-"],
            input=script,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=30,
        )
        self.assertEqual(
            proc.returncode, 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
        self.assertIn("OK", proc.stdout)


class TestAssetManifestParity(unittest.TestCase):
    """Verify centralized desktop/asset_manifest.py across packaging and update workflows."""

    def test_manifest_constants_match_repo_layout(self):
        from desktop import asset_manifest

        self.assertIsInstance(asset_manifest.UI_FILES, tuple)
        self.assertEqual(len(asset_manifest.UI_FILES), 19)
        self.assertEqual(len(set(asset_manifest.UI_FILES)), 19)
        self.assertIn("a11y_live.js", asset_manifest.UI_FILES)
        self.assertIn("csp_sanitizer.js", asset_manifest.UI_FILES)
        self.assertIn("poller.js", asset_manifest.UI_FILES)
        self.assertIn("sse_stream.js", asset_manifest.UI_FILES)
        self.assertIn("keyboard_menu_helper.js", asset_manifest.UI_FILES)
        self.assertIn("theme_init.js", asset_manifest.UI_FILES)
        self.assertIn("markdown_core.js", asset_manifest.UI_FILES)
        self.assertIn("markdown_worker.js", asset_manifest.UI_FILES)
        self.assertIn("rich_render.js", asset_manifest.UI_FILES)
        actual_ui_files = {
            p.name for p in (REPO_ROOT / "desktop" / "ui").iterdir() if p.is_file()
        }
        self.assertEqual(set(asset_manifest.UI_FILES), actual_ui_files)

        self.assertIsInstance(asset_manifest.UI_ROOT_PROTECTED_FILES, frozenset)
        self.assertEqual(
            asset_manifest.UI_ROOT_PROTECTED_FILES, frozenset({"manifest.json"})
        )
        self.assertTrue(
            asset_manifest.UI_ROOT_PROTECTED_FILES.issubset(
                set(asset_manifest.UI_FILES)
            )
        )

        self.assertIsInstance(asset_manifest.RESEARCH_DATA_FILES, tuple)
        self.assertEqual(len(asset_manifest.RESEARCH_DATA_FILES), 12)
        self.assertEqual(len(set(asset_manifest.RESEARCH_DATA_FILES)), 12)
        self.assertIn("openui_spec.json", asset_manifest.RESEARCH_DATA_FILES)
        # Negative control: non-runtime benchmark/sandbox output must stay excluded
        self.assertNotIn("sandbox_results.json", asset_manifest.RESEARCH_DATA_FILES)
        for fname in asset_manifest.RESEARCH_DATA_FILES:
            self.assertTrue(
                (RESEARCH_DIR / fname).is_file(),
                f"Missing research data file listed in manifest: {fname}",
            )

        self.assertIsInstance(
            asset_manifest.RESEARCH_FLAT_ROOT_EXCLUDED_SHIMS, frozenset
        )
        self.assertEqual(
            asset_manifest.RESEARCH_FLAT_ROOT_EXCLUDED_SHIMS,
            frozenset({"desktop_launcher.py", "apply_pending_update.py"}),
        )

        self.assertIsInstance(asset_manifest.DESKTOP_BACKEND_FILES, tuple)
        self.assertIn("asset_manifest.py", asset_manifest.DESKTOP_BACKEND_FILES)
        self.assertIn("apply_pending_update.py", asset_manifest.DESKTOP_BACKEND_FILES)
        self.assertIn("bridge_server.py", asset_manifest.DESKTOP_BACKEND_FILES)
        self.assertIn("desktop_launcher.py", asset_manifest.DESKTOP_BACKEND_FILES)
        self.assertIn("workspace_guard.py", asset_manifest.DESKTOP_BACKEND_FILES)
        for fname in asset_manifest.DESKTOP_BACKEND_FILES:
            self.assertTrue(
                (REPO_ROOT / "desktop" / fname).is_file(),
                f"Missing desktop backend file listed in manifest: {fname}",
            )

    def test_bridge_server_static_ui_routes_covered_by_ui_files(self):
        from desktop.asset_manifest import UI_FILES

        static_block = (
            REPO_ROOT / "desktop" / "bridge" / "routes" / "static.py"
        ).read_text(encoding="utf-8")

        # Match quoted static file routes such as "/index.html", "/style.css", "/app.js", "/manifest.json"
        routed_files = set(
            re.findall(r'"/([A-Za-z0-9_.-]+\.(?:html|css|js|json))"', static_block)
        )
        self.assertGreaterEqual(
            len(routed_files), 7, f"Expected >=7 static UI routes, found {routed_files}"
        )
        for fname in sorted(routed_files):
            self.assertIn(
                fname,
                UI_FILES,
                f"Static UI route /{fname} in desktop/bridge/routes/static.py is missing from UI_FILES",
            )

    def test_package_release_stages_openui_spec_and_asset_manifest_omits_sandbox_results(
        self,
    ):
        import tools.package_release as pkg_mod
        from desktop.asset_manifest import DESKTOP_BACKEND_FILES, RESEARCH_DATA_FILES

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_repo = tmp_path / "repo"
            out_dir = tmp_path / "dist"
            version = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()

            # Version metadata aligned with repo VERSION
            (fake_repo / "VERSION").parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_ROOT / "VERSION", fake_repo / "VERSION")
            (fake_repo / "desktop" / "src-tauri").mkdir(parents=True, exist_ok=True)
            shutil.copy2(
                REPO_ROOT / "desktop" / "src-tauri" / "Cargo.toml",
                fake_repo / "desktop" / "src-tauri" / "Cargo.toml",
            )
            shutil.copy2(
                REPO_ROOT / "desktop" / "src-tauri" / "tauri.conf.json",
                fake_repo / "desktop" / "src-tauri" / "tauri.conf.json",
            )

            # Fake Windows release binaries & Win32 helpers
            (fake_repo / "desktop" / "src-tauri" / "target" / "release").mkdir(
                parents=True, exist_ok=True
            )
            (
                fake_repo
                / "desktop"
                / "src-tauri"
                / "target"
                / "release"
                / "hugur-desktop.exe"
            ).write_bytes(b"MZ-FAKE-DESKTOP")
            (fake_repo / "core" / "target" / "release").mkdir(
                parents=True, exist_ok=True
            )
            (fake_repo / "core" / "target" / "release" / "hugur-core.exe").write_bytes(
                b"MZ-FAKE-HUGUR-CORE"
            )
            (fake_repo / "core" / "target" / "release" / "pai-core.exe").write_bytes(
                b"MZ-FAKE-PAI-CORE"
            )
            (fake_repo / "desktop" / "bin").mkdir(parents=True, exist_ok=True)
            (fake_repo / "desktop" / "bin" / "pai_folder_picker.exe").write_bytes(
                b"MZ-FAKE-PICKER"
            )
            (fake_repo / "desktop" / "bin" / "pai_ui_agent.exe").write_bytes(
                b"MZ-FAKE-UI-AGENT"
            )

            # Real canonical UI, desktop backend files, shared artifact manifest, constitution, and research data
            shutil.copytree(REPO_ROOT / "desktop" / "ui", fake_repo / "desktop" / "ui")
            shutil.copytree(
                REPO_ROOT / "desktop" / "bridge",
                fake_repo / "desktop" / "bridge",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
            for fname in DESKTOP_BACKEND_FILES:
                shutil.copy2(
                    REPO_ROOT / "desktop" / fname, fake_repo / "desktop" / fname
                )
            (fake_repo / "packaging").mkdir(parents=True, exist_ok=True)
            shutil.copy2(
                REPO_ROOT / "packaging" / "release_artifacts.json",
                fake_repo / "packaging" / "release_artifacts.json",
            )
            (fake_repo / "docs").mkdir(parents=True, exist_ok=True)
            shutil.copy2(
                REPO_ROOT / "docs" / "CONSTITUTION.md",
                fake_repo / "docs" / "CONSTITUTION.md",
            )

            (fake_repo / "research").mkdir(parents=True, exist_ok=True)
            shutil.copy2(
                REPO_ROOT / "research" / "hugur.py", fake_repo / "research" / "hugur.py"
            )
            for fname in RESEARCH_DATA_FILES:
                (fake_repo / "research" / fname).parent.mkdir(
                    parents=True, exist_ok=True
                )
                shutil.copy2(
                    REPO_ROOT / "research" / fname, fake_repo / "research" / fname
                )
            # Negative control artifact that must NOT be staged
            (fake_repo / "research" / "sandbox_results.json").write_text(
                '{"ephemeral": true}\n', encoding="utf-8"
            )

            def _fake_build_launcher(out_exe: Path) -> Path:
                out_exe.parent.mkdir(parents=True, exist_ok=True)
                out_exe.write_bytes(b"MZ-FAKE-LAUNCHER")
                return out_exe

            with patch(
                "packaging.build_launcher.build_launcher",
                side_effect=_fake_build_launcher,
            ):
                channel = "beta" if "-" in version else "stable"
                pkg_mod.package_release(version, channel, out_dir, repo_root=fake_repo)

            staging_dir = out_dir / f"pai-desktop-v{version}-win-x64"
            self.assertTrue((staging_dir / "research" / "openui_spec.json").is_file())
            self.assertTrue((staging_dir / "asset_manifest.py").is_file())
            for fname in RESEARCH_DATA_FILES:
                self.assertTrue(
                    (staging_dir / "research" / fname).is_file(),
                    f"Missing staged research/{fname}",
                )
            for fname in DESKTOP_BACKEND_FILES:
                self.assertTrue(
                    (staging_dir / fname).is_file(), f"Missing staged {fname}"
                )
            # Negative control: non-runtime sandbox_results.json must not enter release staging
            self.assertFalse(
                (staging_dir / "research" / "sandbox_results.json").exists()
            )

    def test_check_and_apply_pending_release_slot_preserves_root_files_and_manifest(
        self,
    ):
        import hashlib
        import json
        import zipfile

        from desktop.apply_pending_update import check_and_apply_pending

        with tempfile.TemporaryDirectory() as tmp:
            pai_dir = Path(tmp) / "Programs" / "HUGUR"
            (pai_dir / "ui").mkdir(parents=True, exist_ok=True)
            (pai_dir / "research").mkdir(parents=True, exist_ok=True)

            # Seed existing install with canonical root modules and ADR-005 root manifest.json
            (pai_dir / "VERSION").write_text("1.5.3", encoding="utf-8")
            (pai_dir / "index.html").write_text(
                "<html>old flat</html>", encoding="utf-8"
            )
            (pai_dir / "agent_core.py").write_text(
                "# old agent_core\n", encoding="utf-8"
            )
            (pai_dir / "desktop_launcher.py").write_text(
                "# CANONICAL_ROOT_DESKTOP_LAUNCHER\n", encoding="utf-8"
            )
            (pai_dir / "apply_pending_update.py").write_text(
                "# CANONICAL_ROOT_APPLY_PENDING_UPDATE\n", encoding="utf-8"
            )
            root_manifest = {
                "format": 1,
                "files": {"bin/pai-core.exe": {"sha256": "a" * 64, "size": 12}},
            }
            (pai_dir / "manifest.json").write_text(
                json.dumps(root_manifest), encoding="utf-8"
            )

            staged_zip = Path(tmp) / "pai-desktop-1.5.4-win-x64.zip"
            with zipfile.ZipFile(staged_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("ui/index.html", "<html>new ui</html>")
                zf.writestr("ui/openui_host.js", "// new openui host\n")
                zf.writestr("ui/manifest.json", '{"name": "HUGUR Studio PWA"}')
                zf.writestr("research/agent_core.py", "# updated agent_core\n")
                zf.writestr("research/openui_spec.json", '{"version": "new-spec"}')
                zf.writestr(
                    "research/desktop_launcher.py",
                    "# FORWARDING_SHIM_DO_NOT_COPY_TO_ROOT\n",
                )
                zf.writestr(
                    "research/apply_pending_update.py",
                    "# FORWARDING_SHIM_DO_NOT_COPY_TO_ROOT\n",
                )
            zip_sha = hashlib.sha256(staged_zip.read_bytes()).hexdigest()

            (pai_dir / "pending_update.json").write_text(
                json.dumps(
                    {
                        "target_version": "1.5.4",
                        "staged_path": str(staged_zip),
                        "expected_sha256": zip_sha,
                    }
                ),
                encoding="utf-8",
            )

            with (
                patch.dict(
                    os.environ,
                    {
                        "LOCALAPPDATA": tmp,
                        "PAI_ALLOW_UNSIGNED_DEV_UPDATE": "1",
                        "PAI_ENV": "test",
                    },
                ),
                patch.object(Path, "home", return_value=Path(tmp)),
            ):
                self.assertTrue(check_and_apply_pending())

            # Update activated into immutable release slot releases/1.5.4/
            slot_dir = pai_dir / "releases" / "1.5.4"
            self.assertEqual(
                (slot_dir / "ui" / "index.html").read_text(encoding="utf-8"),
                "<html>new ui</html>",
            )
            self.assertEqual(
                (slot_dir / "ui" / "openui_host.js").read_text(encoding="utf-8"),
                "// new openui host\n",
            )
            self.assertEqual(
                (slot_dir / "research" / "agent_core.py").read_text(encoding="utf-8"),
                "# updated agent_core\n",
            )
            self.assertEqual(
                (slot_dir / "research" / "openui_spec.json").read_text(
                    encoding="utf-8"
                ),
                '{"version": "new-spec"}',
            )
            self.assertIn(
                "HUGUR Studio PWA",
                (slot_dir / "ui" / "manifest.json").read_text(encoding="utf-8"),
            )

            # ADR-005 root manifest.json and canonical root modules remain untouched
            loaded_root = json.loads(
                (pai_dir / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertIn("bin/pai-core.exe", loaded_root.get("files", {}))
            self.assertEqual(
                (pai_dir / "desktop_launcher.py").read_text(encoding="utf-8"),
                "# CANONICAL_ROOT_DESKTOP_LAUNCHER\n",
            )
            self.assertEqual(
                (pai_dir / "apply_pending_update.py").read_text(encoding="utf-8"),
                "# CANONICAL_ROOT_APPLY_PENDING_UPDATE\n",
            )

    def test_apply_pending_update_standalone_flat_root_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            flat_root = Path(tmp)
            shutil.copy2(
                REPO_ROOT / "desktop" / "apply_pending_update.py",
                flat_root / "apply_pending_update.py",
            )

            env = os.environ.copy()
            env.pop("PYTHONPATH", None)

            pos = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    (
                        "import apply_pending_update as apu\n"
                        "assert callable(apu.check_and_apply_pending)\n"
                        "assert callable(apu.resolve_active_release_dir)\n"
                        "print('FLAT_IMPORT_OK')\n"
                    ),
                ],
                cwd=str(flat_root),
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(pos.returncode, 0, pos.stderr)
            self.assertIn("FLAT_IMPORT_OK", pos.stdout)

    def test_update_installed_desktop_pai_deduplicates_json_and_syncs_asset_manifest(
        self,
    ):
        import json
        from collections import Counter

        import tools.update_installed_desktop_pai as dev_updater
        from desktop.asset_manifest import RESEARCH_DATA_FILES

        with tempfile.TemporaryDirectory() as tmp:
            target_pai = Path(tmp) / "Programs" / "HUGUR"
            target_pai.mkdir(parents=True, exist_ok=True)
            (target_pai / "index.html").write_text("<html>old</html>", encoding="utf-8")
            (target_pai / "router.py").write_text("# flat router\n", encoding="utf-8")
            root_manifest = {
                "format": 1,
                "files": {"bin/pai-core.exe": {"sha256": "b" * 64, "size": 9}},
            }
            (target_pai / "manifest.json").write_text(
                json.dumps(root_manifest), encoding="utf-8"
            )

            copied_pairs: list[tuple[Path, Path]] = []
            real_copy2 = shutil.copy2

            def _recording_copy2(src, dst, *args, **kwargs):
                copied_pairs.append((Path(src).resolve(), Path(dst).resolve()))
                return real_copy2(src, dst, *args, **kwargs)

            saved_sys_path = list(sys.path)
            try:
                with (
                    patch.dict(os.environ, {"LOCALAPPDATA": tmp}),
                    patch.object(sys, "platform", "linux"),
                    patch.object(Path, "home", return_value=Path(tmp)),
                    patch.object(
                        dev_updater.shutil, "copy2", side_effect=_recording_copy2
                    ),
                    patch.object(
                        bridge_server, "ensure_win32_user_path_dir", return_value=False
                    ),
                    patch.dict(
                        sys.modules,
                        {
                            "create_desktop_shortcut": MagicMock(
                                create_shortcuts=lambda: None
                            )
                        },
                    ),
                    patch(
                        "packaging.build_launcher.build_launcher",
                        side_effect=RuntimeError("skip launcher build"),
                    ),
                ):
                    ok = dev_updater.update_pai_installation()
            finally:
                sys.path[:] = saved_sys_path

            self.assertTrue(ok)

            # asset_manifest.py and workspace_guard.py synced alongside apply_pending_update.py in both root and desktop/
            self.assertTrue((target_pai / "asset_manifest.py").is_file())
            self.assertTrue((target_pai / "desktop" / "asset_manifest.py").is_file())
            self.assertTrue((target_pai / "workspace_guard.py").is_file())
            self.assertTrue((target_pai / "desktop" / "workspace_guard.py").is_file())
            self.assertTrue((target_pai / "apply_pending_update.py").is_file())
            self.assertTrue(
                (target_pai / "desktop" / "apply_pending_update.py").is_file()
            )

            # Root ADR-005 manifest.json preserved
            loaded_root = json.loads(
                (target_pai / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertIn("bin/pai-core.exe", loaded_root.get("files", {}))

            # Forwarding shims from research/ never copied to install root
            root_launcher_sources = [
                src
                for src, dst in copied_pairs
                if dst == (target_pai / "desktop_launcher.py").resolve()
            ]
            self.assertEqual(
                root_launcher_sources,
                [(REPO_ROOT / "desktop" / "desktop_launcher.py").resolve()],
            )
            root_updater_sources = [
                src
                for src, dst in copied_pairs
                if dst == (target_pai / "apply_pending_update.py").resolve()
            ]
            self.assertEqual(
                root_updater_sources,
                [(REPO_ROOT / "desktop" / "apply_pending_update.py").resolve()],
            )

            # Each research JSON file synced exactly once per target directory (research/ and flat root)
            dst_counts = Counter(dst for _, dst in copied_pairs)
            for data_name in RESEARCH_DATA_FILES:
                self.assertEqual(
                    dst_counts[(target_pai / "research" / data_name).resolve()],
                    1,
                    f"Expected exactly 1 copy to research/{data_name}",
                )
                self.assertEqual(
                    dst_counts[(target_pai / data_name).resolve()],
                    1,
                    f"Expected exactly 1 copy to flat root {data_name}",
                )


if __name__ == "__main__":
    unittest.main()
