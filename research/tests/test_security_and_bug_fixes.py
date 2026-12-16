"""Exploration and preservation tests for BUG-1 through BUG-8 (security-and-bug-fixes spec)."""

from __future__ import annotations

import ast
import importlib
import importlib.util
import logging
import logging.handlers
import os
import random
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

try:
    import _bootstrap  # noqa: F401
except ImportError:
    import tests._bootstrap  # noqa: F401

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))


def _ast_bare_except_pass_sites(file_path: Path) -> list[tuple[int, str]]:
    """Return (lineno, type_name) for `except Exception: pass` or bare `except: pass` blocks."""
    tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    sites: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                if node.type is None or (
                    isinstance(node.type, ast.Name)
                    and node.type.id in ("Exception", "BaseException")
                ):
                    tname = ast.unparse(node.type) if node.type else "bare"
                    sites.append((node.lineno, tname))
    return sorted(sites)


class TestBug1ShellInjection(unittest.TestCase):
    """BUG-1: No shell=True subprocess calls in tools/update_installed_desktop_pai.py."""

    TARGET = REPO_ROOT / "tools" / "update_installed_desktop_pai.py"

    def test_exploration_no_shell_true_or_string_commands(self) -> None:
        tree = ast.parse(
            self.TARGET.read_text(encoding="utf-8"), filename=str(self.TARGET)
        )
        offenders: list[tuple[int, str]] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if (
                    isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "subprocess"
                ):
                    if node.func.attr in (
                        "run",
                        "check_output",
                        "Popen",
                        "call",
                        "check_call",
                    ):
                        has_shell_true = any(
                            kw.arg == "shell"
                            and isinstance(kw.value, ast.Constant)
                            and kw.value.value is True
                            for kw in node.keywords
                        )
                        is_str_cmd = (
                            bool(node.args)
                            and isinstance(node.args[0], (ast.Constant, ast.JoinedStr))
                            and (
                                not isinstance(node.args[0], ast.Constant)
                                or isinstance(node.args[0].value, str)
                            )
                        )
                        if has_shell_true or is_str_cmd:
                            offenders.append((node.lineno, ast.unparse(node)))
        self.assertEqual(
            offenders,
            [],
            f"Found unsafe subprocess calls with shell=True or string arg: {offenders}",
        )

    def test_preservation_process_termination_outcome(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "update_installed_desktop_pai_test", str(self.TARGET)
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as tmp:
            local_app = Path(tmp)
            target = local_app / "Programs" / "HUGUR"
            target.mkdir(parents=True)
            with (
                patch.dict(os.environ, {"LOCALAPPDATA": str(local_app)}),
                patch.object(sys, "platform", "win32"),
                patch("subprocess.run") as mock_run,
                patch(
                    "subprocess.check_output", return_value="1234\n5678\n"
                ) as mock_co,
                patch("time.sleep"),
                patch.dict(
                    sys.modules,
                    {
                        "packaging.build_launcher": MagicMock(
                            build_launcher=lambda p: p
                        ),
                        "desktop.bridge_server": MagicMock(
                            ensure_win32_user_path_dir=lambda _d: False
                        ),
                        "create_desktop_shortcut": MagicMock(
                            create_shortcuts=lambda: None
                        ),
                    },
                ),
                patch.object(Path, "home", return_value=local_app),
            ):
                ok = mod.update_pai_installation()
            self.assertTrue(ok)
            self.assertGreaterEqual(mock_run.call_count, 2)
            mock_co.assert_called_once()
            for call in mock_run.call_args_list:
                self.assertFalse(call.kwargs.get("shell", False))
                self.assertIsInstance(call.args[0], list)
                for elem in call.args[0]:
                    self.assertNotIn("&&", elem)
                    self.assertNotIn(";", elem)


class TestBug2TerminalAllowlistTOCTOU(unittest.TestCase):
    """BUG-2: Atomic snapshot check in terminal_executor.is_session_allowed."""

    def setUp(self) -> None:
        import terminal_executor

        self.te = terminal_executor
        self.te.clear_session_allowlist()

    def tearDown(self) -> None:
        self.te.clear_session_allowlist()

    def test_exploration_concurrent_allow_and_clear_consistent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            errors: list[str] = []
            stop = threading.Event()

            def mutator() -> None:
                for _ in range(150):
                    self.te.allow_prefix_for_session(td, "npm run dev -- --port 3000")
                    self.te.clear_session_allowlist(td)
                stop.set()

            def reader() -> None:
                while not stop.is_set():
                    res = self.te.is_session_allowed(
                        "powershell", "npm run dev -- --port 3000", cwd=td
                    )
                    if not isinstance(res, bool):
                        errors.append(f"Unexpected non-bool result: {res!r}")

            t_mut = threading.Thread(target=mutator)
            t_read = threading.Thread(target=reader)
            t_mut.start()
            t_read.start()
            t_mut.join(timeout=10)
            stop.set()
            t_read.join(timeout=10)
            self.assertEqual(errors, [])

            # Inspect source to confirm snapshot pattern (frozenset copy inside lock)
            src = (RESEARCH_DIR / "terminal_executor.py").read_text(encoding="utf-8")
            tree = ast.parse(src)
            fn_node = next(
                n
                for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.name == "is_session_allowed"
            )
            fn_src = ast.get_source_segment(src, fn_node) or ""
            self.assertIn(
                "frozenset",
                fn_src,
                "is_session_allowed must copy allowlist to an immutable frozenset snapshot under lock",
            )

    def test_preservation_single_thread_allowlist_semantics(self) -> None:
        rng = random.Random(42)
        with tempfile.TemporaryDirectory() as td:
            cmds = [
                "npm run dev -- --port 3000",
                "pytest -q",
                "cargo test",
                "git status",
            ]
            expected: set[str] = set()
            for _ in range(60):
                op = rng.choice(["allow", "check", "clear"])
                cmd = rng.choice(cmds)
                pref = self.te.extract_permission_prefix(cmd)
                if op == "allow":
                    res = self.te.allow_prefix_for_session(td, cmd)
                    self.assertEqual(res, pref)
                    expected.add(pref)
                elif op == "clear":
                    self.te.clear_session_allowlist(td)
                    expected.clear()
                else:
                    got = self.te.is_session_allowed("powershell", cmd, cwd=td)
                    self.assertEqual(got, pref in expected)


class TestBug3SilentExceptLogging(unittest.TestCase):
    """BUG-3: Bare except Exception: pass blocks replaced with structured logging."""

    def test_exploration_no_unlogged_bare_except_pass(self) -> None:
        # terminal_executor.py & sandbox_win32.py must have zero bare except Exception: pass
        for rel in ("research/sandbox_win32.py", "research/terminal_executor.py"):
            sites = _ast_bare_except_pass_sites(REPO_ROOT / rel)
            self.assertEqual(
                sites, [], f"Bare except: pass still present in {rel}: {sites}"
            )

        # bridge_server.py may only keep the 3 pre-logging / logger-itself bootstrap handlers
        bridge_path = REPO_ROOT / "desktop" / "bridge_server.py"
        bridge_sites = _ast_bare_except_pass_sites(bridge_path)
        # Derive the bootstrap stdio/append_log region from AST function spans rather than
        # hardcoded line numbers so formatting changes cannot shift the boundary.
        bridge_tree = ast.parse(
            bridge_path.read_text(encoding="utf-8"), filename=str(bridge_path)
        )
        safe_asdict_end: int | None = None
        append_log_end: int | None = None
        for node in bridge_tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == "_safe_asdict":
                safe_asdict_end = node.end_lineno
            elif isinstance(node, ast.FunctionDef) and node.name == "append_log":
                append_log_end = node.end_lineno
        self.assertIsNotNone(
            safe_asdict_end, "_safe_asdict not found in bridge_server.py"
        )
        self.assertIsNotNone(append_log_end, "append_log not found in bridge_server.py")
        non_bootstrap = [
            (ln, tn)
            for (ln, tn) in bridge_sites
            if ln <= safe_asdict_end or ln > append_log_end
        ]
        self.assertEqual(
            non_bootstrap,
            [],
            f"Bare except: pass blocks still present in desktop/bridge_server.py: {non_bootstrap}",
        )
        self.assertLessEqual(
            len(bridge_sites),
            3,
            f"Expected at most 3 bootstrap except: pass handlers in desktop/bridge_server.py, got: {bridge_sites}",
        )

    def test_exploration_mock_exceptions_emit_log_records(self) -> None:
        import terminal_executor

        handler = logging.handlers.MemoryHandler(capacity=100)
        te_logger = logging.getLogger("terminal_executor")
        orig_level = te_logger.level
        te_logger.setLevel(logging.DEBUG)
        te_logger.addHandler(handler)
        try:
            with patch.object(
                terminal_executor, "_probe_tcp_open", side_effect=RuntimeError("boom")
            ):
                url = terminal_executor._detect_descendant_listening_url(
                    0, "listening on port 5173", Path(".")
                )
            self.assertEqual(url, "")
            self.assertTrue(
                any(
                    r.levelno >= logging.DEBUG
                    and "descendant" in r.getMessage().lower()
                    for r in handler.buffer
                ),
                f"Expected debug log record from terminal_executor, got: {handler.buffer}",
            )
        finally:
            te_logger.removeHandler(handler)
            te_logger.setLevel(orig_level)

    def test_preservation_happy_path_produces_no_warnings(self) -> None:
        import terminal_executor

        handler = logging.handlers.MemoryHandler(capacity=100)
        te_logger = logging.getLogger("terminal_executor")
        te_logger.addHandler(handler)
        try:
            url = terminal_executor._detect_descendant_listening_url(
                0, "http://127.0.0.1:5173 ready", Path(".")
            )
            self.assertEqual(url, "http://127.0.0.1:5173")
            warnings = [r for r in handler.buffer if r.levelno >= logging.WARNING]
            self.assertEqual(warnings, [])
        finally:
            te_logger.removeHandler(handler)


class TestBug4LoggingMigration(unittest.TestCase):
    """BUG-4: Diagnostic print() calls migrated to logging."""

    def test_exploration_no_diagnostic_print_calls(self) -> None:
        targets = [
            REPO_ROOT / "tools" / "update_installed_desktop_pai.py",
            REPO_ROOT / "research" / "hardware_telemetry.py",
            REPO_ROOT / "research" / "agent_core.py",
        ]
        for path in targets:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            prints = [
                n.lineno
                for n in ast.walk(tree)
                if isinstance(n, ast.Call)
                and isinstance(n.func, ast.Name)
                and n.func.id == "print"
            ]
            self.assertEqual(
                prints,
                [],
                f"Found remaining print() calls in {path.name}: lines {prints}",
            )

        # In eval_harness.py, only JSON stdout output (`json.dumps(...)`) may use print()
        eh_path = REPO_ROOT / "research" / "eval_harness.py"
        eh_src = eh_path.read_text(encoding="utf-8")
        eh_tree = ast.parse(eh_src, filename=str(eh_path))
        non_json_prints = []
        for n in ast.walk(eh_tree):
            if (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Name)
                and n.func.id == "print"
            ):
                seg = ast.unparse(n)
                if "json.dumps" not in seg:
                    non_json_prints.append((n.lineno, seg))
        self.assertEqual(
            non_json_prints,
            [],
            f"Non-JSON print() calls in eval_harness.py: {non_json_prints}",
        )

        # In main.py, diagnostic functions show_hardware_status (non-json) and run_benchmark use logging
        main_path = REPO_ROOT / "research" / "main.py"
        main_tree = ast.parse(
            main_path.read_text(encoding="utf-8"), filename=str(main_path)
        )
        for fn_name in ("show_hardware_status", "run_benchmark"):
            fn_node = next(
                n
                for n in ast.walk(main_tree)
                if isinstance(n, ast.FunctionDef) and n.name == fn_name
            )
            bad = [
                (n.lineno, ast.unparse(n))
                for n in ast.walk(fn_node)
                if isinstance(n, ast.Call)
                and isinstance(n.func, ast.Name)
                and n.func.id == "print"
                and "json.dumps" not in ast.unparse(n)
            ]
            self.assertEqual(
                bad, [], f"Diagnostic print() calls remain in main.py:{fn_name}: {bad}"
            )

    def test_preservation_logging_records_emitted(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "update_installed_desktop_pai_log_test",
            str(REPO_ROOT / "tools" / "update_installed_desktop_pai.py"),
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        handler = logging.handlers.MemoryHandler(capacity=100)
        logger = logging.getLogger(mod.__name__)
        orig_level = logger.level
        logger.setLevel(logging.INFO)
        logger.addHandler(handler)
        try:
            with patch.dict(os.environ, {"LOCALAPPDATA": ""}, clear=False):
                ok = mod.update_pai_installation()
            self.assertFalse(ok)
            self.assertTrue(
                any(
                    r.levelno == logging.ERROR and "LOCALAPPDATA" in r.getMessage()
                    for r in handler.buffer
                ),
                f"Expected ERROR log record, got: {handler.buffer}",
            )
        finally:
            logger.removeHandler(handler)
            logger.setLevel(orig_level)


class TestBug5SandboxMagicNumber(unittest.TestCase):
    """BUG-5: Named constant _JOB_MEMORY_HEADROOM_MULTIPLIER in sandbox_win32.py."""

    def test_exploration_no_bare_max_2_literal(self) -> None:
        sb_path = REPO_ROOT / "research" / "sandbox_win32.py"
        src = sb_path.read_text(encoding="utf-8")
        self.assertNotIn("max(2,", src)
        tree = ast.parse(src, filename=str(sb_path))
        setup_fn = next(
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.FunctionDef) and n.name == "setup"
        )
        for node in ast.walk(setup_fn):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "max"
            ):
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and arg.value == 2:
                        self.fail(
                            "Bare literal 2 found inside max() in Win32Sandbox.setup"
                        )

    def test_preservation_memory_limit_numeric_equivalence(self) -> None:
        import sandbox_win32

        self.assertEqual(sandbox_win32._JOB_MEMORY_HEADROOM_MULTIPLIER, 2)
        rng = random.Random(99)
        for _ in range(50):
            mb = rng.randint(64, 2048)
            procs = rng.randint(1, 16)
            mem_bytes = int(mb * 1024 * 1024)
            got = int(
                mem_bytes * max(sandbox_win32._JOB_MEMORY_HEADROOM_MULTIPLIER, procs)
            )
            expected = int(mem_bytes * max(2, procs))
            self.assertEqual(got, expected)


class TestBug6ErrorHandlingConventions(unittest.TestCase):
    """BUG-6: Per-category error handling convention documented in modules and CONTRIBUTING.md."""

    def test_exploration_conventions_documented(self) -> None:
        for rel, needle in (
            ("research/credential_store.py", "raise"),
            ("research/terminal_executor.py", "Tuple"),
            ("research/sandbox_win32.py", "raise"),
        ):
            doc = (
                ast.get_docstring(
                    ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"))
                )
                or ""
            )
            self.assertIn(
                "Error handling convention", doc, f"Missing convention note in {rel}"
            )
            self.assertIn(
                needle, doc, f"Expected {needle!r} convention in {rel} docstring"
            )

        contrib = (REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
        self.assertIn("## Error Handling Conventions", contrib)

    def test_preservation_runtime_error_types_unchanged(self) -> None:
        import credential_store
        import terminal_executor

        with self.assertRaises(credential_store.CredentialStoreError):
            credential_store.unprotect_secret("dpapi:not-valid-base64!!!")

        tier, reason = terminal_executor.assess_terminal_command("powershell", "")
        self.assertEqual(tier, "blocked")
        self.assertIsInstance(reason, str)

        res = terminal_executor.start_dev_server_task("format c: /fs:ntfs")
        self.assertIsInstance(res, dict)
        self.assertFalse(res["success"])


class TestBug7DpapiPortabilityWarnings(unittest.TestCase):
    """BUG-7: DPAPI machine/profile binding warnings documented in credential_store.py."""

    def test_exploration_dpapi_warnings_present(self) -> None:
        import credential_store

        mod_doc = (
            ast.get_docstring(
                ast.parse(
                    (RESEARCH_DIR / "credential_store.py").read_text(encoding="utf-8")
                )
            )
            or ""
        )
        self.assertIn("DPAPI", mod_doc)
        self.assertIn("irrecoverable", mod_doc)

        prot_doc = credential_store.protect_secret.__doc__ or ""
        self.assertIn("PORTABILITY WARNING", prot_doc)
        self.assertIn("machine", prot_doc.lower())
        self.assertIn("profile", prot_doc.lower())

        unprot_doc = credential_store.unprotect_secret.__doc__ or ""
        self.assertIn("PORTABILITY NOTE", unprot_doc)
        self.assertIn("different machine", unprot_doc.lower())

    def test_preservation_dpapi_roundtrip_unchanged(self) -> None:
        import credential_store

        blob = credential_store.protect_secret("hello-hugur-secret")
        if sys.platform == "win32":
            self.assertTrue(blob.startswith("dpapi:"))
        else:
            self.assertEqual(blob, "hello-hugur-secret")
        self.assertEqual(credential_store.unprotect_secret(blob), "hello-hugur-secret")


class TestBug8BridgeServerImportConsolidation(unittest.TestCase):
    """BUG-8: Consolidated research import helper in desktop/bridge_server.py."""

    BRIDGE_PATH = REPO_ROOT / "desktop" / "bridge_server.py"

    def test_exploration_no_duplicate_try_except_import_blocks(self) -> None:
        src = self.BRIDGE_PATH.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(self.BRIDGE_PATH))
        from_research_blocks = 0
        bare_fallback_blocks = 0
        for node in tree.body:
            if isinstance(node, ast.Try):
                has_research_from = any(
                    isinstance(s, ast.ImportFrom)
                    and s.module
                    and s.module.startswith("research")
                    for s in node.body
                )
                has_bare_from = any(
                    isinstance(s, ast.ImportFrom)
                    and s.module
                    and not s.module.startswith("research")
                    for h in node.handlers
                    for s in h.body
                )
                if has_research_from and has_bare_from:
                    from_research_blocks += 1
                    bare_fallback_blocks += 1
        self.assertEqual(
            from_research_blocks,
            0,
            "Found duplicated top-level try/except research import blocks",
        )
        self.assertEqual(bare_fallback_blocks, 0)
        self.assertIn("def _import_research_module", src)

    def test_preservation_imports_resolve_in_both_modes(self) -> None:
        expected_attrs = (
            "CLOUD_PROVIDERS",
            "query_cloud_ai",
            "verify_text_claims",
            "is_internet_enabled",
            "AIDetector",
            "parse_thinking_response",
            "HardwareTelemetry",
            "DesktopController",
            "DesktopOrchestrator",
            "ingest",
            "terminal_executor",
        )
        # Mode 1: standard repo import (research.X available)
        spec = importlib.util.spec_from_file_location(
            "bridge_server_mode1_test", str(self.BRIDGE_PATH)
        )
        mod1 = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod1)
        for attr in expected_attrs:
            self.assertTrue(hasattr(mod1, attr), f"Mode 1 missing attribute {attr}")

        # Mode 2: simulated flat-directory deployment where `research.<mod>` fails ImportError
        orig_import = importlib.import_module

        def fake_import(name: str, package: str | None = None):
            if name.startswith("research."):
                raise ImportError(f"Simulated flat deployment: {name}")
            return orig_import(name, package)

        spec2 = importlib.util.spec_from_file_location(
            "bridge_server_mode2_test", str(self.BRIDGE_PATH)
        )
        mod2 = importlib.util.module_from_spec(spec2)
        with patch("importlib.import_module", side_effect=fake_import):
            spec2.loader.exec_module(mod2)
        for attr in expected_attrs:
            self.assertTrue(hasattr(mod2, attr), f"Mode 2 missing attribute {attr}")


class TestTerminalCommandClassifierHardening(unittest.TestCase):
    """Regression tests for shell chaining, control-character, and pipeline-stage hardening."""

    def setUp(self) -> None:
        import terminal_executor

        self.te = terminal_executor
        self.te.clear_session_allowlist()

    def tearDown(self) -> None:
        self.te.clear_session_allowlist()

    def test_shell_chaining_and_control_tokens_require_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td)
            exec_cases = [
                (
                    "cmd",
                    f"whoami $(touch {run_dir / 'canary_subshell'})",
                    run_dir / "canary_subshell",
                ),
                (
                    "cmd",
                    f"whoami \ntouch {run_dir / 'canary_newline'}",
                    run_dir / "canary_newline",
                ),
                (
                    "cmd",
                    f"whoami | touch {run_dir / 'canary_pipe'}",
                    run_dir / "canary_pipe",
                ),
                (
                    "cmd",
                    f"whoami & touch {run_dir / 'canary_amp'}",
                    run_dir / "canary_amp",
                ),
                (
                    "cmd",
                    f"whoami --nonexistent-flag-xyz || touch {run_dir / 'canary_or'}",
                    run_dir / "canary_or",
                ),
            ]
            for shell_kind, cmd, canary in exec_cases:
                tier, _ = self.te.assess_terminal_command(
                    shell_kind, cmd, cwd=str(run_dir)
                )
                self.assertEqual(
                    tier, "confirm_required", f"Expected confirm_required for {cmd!r}"
                )
                res = self.te.run_terminal_task(
                    command=cmd, shell_kind=shell_kind, cwd=str(run_dir), approved=False
                )
                self.assertFalse(res.get("success"))
                self.assertTrue(
                    res.get("needs_confirmation"),
                    f"Expected needs_confirmation for {cmd!r}",
                )
                self.assertFalse(
                    canary.exists(), f"Canary file must not be created for {cmd!r}"
                )

    def test_additional_metacharacters_and_escapes_require_confirmation(self) -> None:
        dangerous_cmds = [
            ("cmd", "whoami\rtouch x"),
            ("cmd", "whoami\x00touch x"),
            ("cmd", "whoami; id"),
            ("cmd", "whoami > out.txt"),
            ("cmd", "whoami < in.txt"),
            ("cmd", "whoami `id`"),
            ("cmd", "whoami ${HOME}"),
            ("cmd", "whoami ^& id"),
            ("cmd", "whoami %COMSPEC%"),
            ("cmd", "whoami !PATH!"),
            ("cmd", 'whoami "a;b"'),
            ("cmd", "whoami 'a|b'"),
            ("cmd", "whoami (id)"),
            ("cmd", "git status | cat"),
            ("powershell", "Get-Date; Write-Output MARKER"),
            ("powershell", "Get-Date & Write-Output MARKER"),
            ("powershell", "Get-Date || Write-Output MARKER"),
            ("powershell", "Get-Date\nWrite-Output MARKER"),
            ("powershell", "Get-Date $(Write-Output MARKER)"),
            ("powershell", "Get-Date ${env:PATH}"),
            ("powershell", "Get-Date `n Write-Output MARKER"),
            ("powershell", "Get-Date | % { $_ }"),
        ]
        for shell_kind, cmd in dangerous_cmds:
            tier, _ = self.te.assess_terminal_command(shell_kind, cmd)
            self.assertEqual(
                tier,
                "confirm_required",
                f"Expected confirm_required for ({shell_kind}, {cmd!r})",
            )

    def test_powershell_pipeline_stages_and_boundaries_validated(self) -> None:
        unsafe_ps = [
            "Get-Date | select * | Write-Output MARKER",
            "Get-Process | Select-Object -First 3 | Remove-Item foo",
            "Get-Service | Where-Object { $_.Status -eq 'Running' }",
            "Get-Process | Select-Object @{n='x';e={calc.exe}}",
            "Get-DateEvil",
            "Get-Date | Select-ObjectEvil -First 1",
            "Get-Date | ",
            "Get-Date | | Select-Object -First 1",
            "Get-Date (calc.exe)",
        ]
        for cmd in unsafe_ps:
            tier, _ = self.te.assess_terminal_command("powershell", cmd)
            self.assertEqual(
                tier,
                "confirm_required",
                f"Expected confirm_required for PS cmd {cmd!r}",
            )

        # Safe single-stage and multi-stage read-only PowerShell pipelines remain readonly
        safe_ps = [
            "Get-Date",
            "Get-Process | Select-Object -First 3",
            "Get-Process | Sort-Object CPU -Descending | Select-Object -First 3",
            "Get-Service | Where-Object Status -eq Running | ft -AutoSize",
        ]
        for cmd in safe_ps:
            tier, _ = self.te.assess_terminal_command("powershell", cmd)
            self.assertEqual(
                tier, "readonly", f"Expected readonly for safe PS cmd {cmd!r}"
            )

    def test_session_allowlist_and_dev_server_reject_chaining(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pref = self.te.allow_prefix_for_session(td, "npm run dev -- --port 3000")
            self.assertEqual(pref, "npm run dev")

            # Clean non-chained command remains session_allowed
            tier_ok, _ = self.te.assess_terminal_command(
                "powershell", "npm run dev", cwd=td
            )
            self.assertEqual(tier_ok, "session_allowed")
            self.assertTrue(self.te.is_dev_server_command("npm run dev"))

            chained_variants = [
                "npm run dev\ntouch pwn",
                "npm run dev\rtouch pwn",
                "npm run dev\x00touch pwn",
                "npm run dev & touch pwn",
                "npm run dev | cat",
                "npm run dev || id",
                "npm run dev $(id)",
                "npm run dev ${HOME}",
                "npm run dev ^& id",
                "npm run dev %TEMP%",
                "npm run dev !PATH!",
            ]
            for cmd in chained_variants:
                self.assertEqual(
                    self.te.extract_permission_prefix(cmd),
                    "",
                    f"Prefix must be empty for {cmd!r}",
                )
                self.assertFalse(
                    self.te.is_dev_server_command(cmd),
                    f"Dev server check must reject {cmd!r}",
                )
                self.assertIsNone(
                    self.te.allow_prefix_for_session(td, cmd),
                    f"Allowlist must reject {cmd!r}",
                )
                tier, _ = self.te.assess_terminal_command("powershell", cmd, cwd=td)
                self.assertEqual(
                    tier,
                    "confirm_required",
                    f"Session allowlist must not approve {cmd!r}",
                )
                res = self.te.run_terminal_task(
                    command=cmd, shell_kind="cmd", cwd=td, approved=False
                )
                self.assertTrue(
                    res.get("needs_confirmation"),
                    f"run_terminal_task must gate {cmd!r}",
                )

    def test_preservation_safe_readonly_cmd_commands(self) -> None:
        safe_cmds = [
            ("cmd", "git status"),
            ("cmd", "git status --short"),
            ("cmd", "git status -sb"),
            ("cmd", "git branch"),
            ("cmd", "git branch --list"),
            ("cmd", "git branch -av"),
            ("cmd", "git branch --show-current"),
            ("cmd", "git remote -v"),
            ("cmd", "git log -n 5 --oneline"),
            ("cmd", "git log -n5 --oneline --stat"),
            ("cmd", "whoami"),
            ("cmd", "ipconfig /all"),
            ("powershell", "git status"),
        ]
        for shell_kind, cmd in safe_cmds:
            tier, _ = self.te.assess_terminal_command(shell_kind, cmd)
            self.assertEqual(
                tier,
                "readonly",
                f"Expected readonly for safe cmd ({shell_kind}, {cmd!r})",
            )

    def test_bare_interpreters_shells_and_unknown_binaries_rejected_from_session_allowlist(
        self,
    ) -> None:
        rejected_cmds = [
            "python script.py",
            'python3 -c "print(1)"',
            "python.exe script.py",
            r"C:\Python312\python.exe script.py",
            "/usr/bin/python3 script.py",
            "py script.py",
            "node app.js",
            "deno run app.ts",
            "bun run app.ts",
            "cmd /c dir",
            "cmd.exe /c dir",
            "powershell -NoProfile -File safe.ps1",
            'powershell.exe -Command "Write-Host hi"',
            "pwsh -File safe.ps1",
            'sh -c "echo hi"',
            "bash script.sh",
            "zsh script.zsh",
            "wsl ls",
            "cscript foo.vbs",
            "wscript foo.vbs",
            "python -m pip install evil",
            "python3 -m http.client",
            "curl https://example.com",
            "git -c core.sshCommand=evil status",
            "npm exec evil",
            "pnpm dlx evil",
            "unknown_tool --flag",
        ]
        with tempfile.TemporaryDirectory() as td:
            for cmd in rejected_cmds:
                self.assertEqual(
                    self.te.extract_permission_prefix(cmd),
                    "",
                    f"Expected empty prefix for {cmd!r}",
                )
                self.assertIsNone(
                    self.te.allow_prefix_for_session(td, cmd),
                    f"Expected allow_prefix_for_session to return None for {cmd!r}",
                )

    def test_git_mutating_and_file_writing_flags_require_confirmation(self) -> None:
        unsafe_git_cmds = [
            "git log -n 1 --output=/tmp/out.txt",
            "git log -n 1 --output /tmp/out.txt",
            "git log -n 1 --ext-diff",
            "git log -n 0 --oneline",
            "git branch -D canary-branch",
            "git branch -d canary-branch",
            "git branch -vD canary-branch",
            "git branch -f canary-branch",
            "git branch -m old new",
            "git branch -M old new",
            "git branch -c old new",
            "git branch -C old new",
            "git branch --delete canary-branch",
            "git branch --force canary-branch",
            "git branch --move old new",
            "git branch --copy old new",
            "git branch new-branch",
            "git branch --list -D canary-branch",
            "git status --output=/tmp/out.txt",
            "git remote -v add origin https://example.invalid/repo.git",
        ]
        for cmd in unsafe_git_cmds:
            tier, _ = self.te.assess_terminal_command("cmd", cmd)
            self.assertEqual(
                tier, "confirm_required", f"Expected confirm_required for {cmd!r}"
            )

    def test_git_log_output_and_branch_delete_blocked_end_to_end_in_repo(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            repo_dir = Path(td)
            subprocess.run(
                ["git", "init"], cwd=str(repo_dir), check=True, capture_output=True
            )
            subprocess.run(
                ["git", "config", "user.email", "test@example.com"],
                cwd=str(repo_dir),
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "config", "user.name", "Test"],
                cwd=str(repo_dir),
                check=True,
                capture_output=True,
            )
            (repo_dir / "README.md").write_text("hello\n", encoding="utf-8")
            subprocess.run(
                ["git", "add", "README.md"],
                cwd=str(repo_dir),
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "commit", "-m", "init"],
                cwd=str(repo_dir),
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "branch", "canary-branch"],
                cwd=str(repo_dir),
                check=True,
                capture_output=True,
            )

            canary_out = repo_dir / "canary_log.txt"
            tier_write, _ = self.te.assess_terminal_command(
                "cmd", f"git log -n 1 --output={canary_out}", cwd=str(repo_dir)
            )
            res_write = self.te.run_terminal_task(
                f"git log -n 1 --output={canary_out}",
                shell_kind="cmd",
                cwd=str(repo_dir),
                approved=False,
            )
            self.assertEqual(tier_write, "confirm_required")
            self.assertTrue(res_write.get("needs_confirmation"))
            self.assertFalse(canary_out.exists())

            tier_del, _ = self.te.assess_terminal_command(
                "cmd", "git branch -D canary-branch", cwd=str(repo_dir)
            )
            res_del = self.te.run_terminal_task(
                "git branch -D canary-branch",
                shell_kind="cmd",
                cwd=str(repo_dir),
                approved=False,
            )
            self.assertEqual(tier_del, "confirm_required")
            self.assertTrue(res_del.get("needs_confirmation"))

            branches = subprocess.run(
                ["git", "branch", "--list", "canary-branch"],
                cwd=str(repo_dir),
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            self.assertIn("canary-branch", branches)

    def test_powershell_fs_and_network_probes_require_confirmation(self) -> None:
        probe_cmds = [
            "Get-ChildItem",
            "Get-ChildItem C:\\",
            "Get-ChildItem | Select-Object -First 5",
            "Test-Connection 127.0.0.1",
            "Test-NetConnection 127.0.0.1 -Port 80",
            "Resolve-DnsName example.invalid",
        ]
        for cmd in probe_cmds:
            tier, _ = self.te.assess_terminal_command("powershell", cmd)
            self.assertEqual(
                tier, "confirm_required", f"Expected confirm_required for probe {cmd!r}"
            )

    def test_interpreter_and_shell_session_prefixes_restricted(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            disallowed_cmds = [
                "python script.py",
                "python3 benign_script.py",
                "py script.py",
                "python.exe benign_script.py",
                "python.bat script.py",
                "pythonw script.py",
                "pythonw.exe script.py",
                "pythonw3.12 script.py",
                "pyw script.py",
                "pyw.exe -m pytest",
                "PYTHON.EXE -c print(1)",
                "C:\\Python312\\python.exe script.py",
                '"C:\\Program Files\\Python312\\python.exe" script.py',
                '"C:\\Program Files\\Python312\\python.exe" -c print(1)',
                '"C:\\Program Files\\PowerShell\\7\\pwsh.exe" -Command Get-Date',
                '"C:\\Program Files\\nodejs\\node.exe" app.js',
                '"C:\\Program Files\\Python312\\python.exe script.py',
                "python.exe. script.py",
                "/usr/bin/python3 script.py",
                "python3.12 script.py",
                "python3 -m http.server 8000",
                "python -m pip install foo",
                "node app.js",
                "node.exe -e 1",
                "node.cmd app.js",
                "bash -c id",
                "sh script.sh",
                "cmd /c dir",
                "cmd.exe /c dir",
                "cmd.bat /c dir",
                "powershell -Command Get-Date",
                "PowerShell.EXE -NoProfile -Command Get-Date",
                "pwsh -Command Get-Date",
                "pwsh.exe -Command Get-Date",
                "wsl -e id",
                "wsl.exe -- ls",
            ]
            for cmd in disallowed_cmds:
                self.assertEqual(
                    self.te.extract_permission_prefix(cmd),
                    "",
                    f"Expected empty prefix for {cmd!r}",
                )
                self.assertIsNone(
                    self.te.allow_prefix_for_session(td, cmd),
                    f"Expected allow_prefix_for_session to return None for {cmd!r}",
                )

            # Approving a bare interpreter script must never auto-approve another script
            self.assertFalse(
                self.te.is_session_allowed("powershell", "python evil.py", cwd=td)
            )
            tier_py, _ = self.te.assess_terminal_command(
                "powershell", "python evil.py", cwd=td
            )
            self.assertEqual(tier_py, "confirm_required")
            tier_ps, _ = self.te.assess_terminal_command(
                "powershell", "powershell -NoProfile -File evil.ps1", cwd=td
            )
            self.assertEqual(tier_ps, "confirm_required")

    def test_allowlisted_project_runners_permitted_for_session(self) -> None:
        allowed_cases = [
            ("npm run dev -- --port 3000", "npm run dev"),
            ("pnpm run build", "pnpm run build"),
            ("yarn test", "yarn test"),
            ("cargo test --release", "cargo test"),
            ("git status --short", "git status"),
            ("pytest -q", "pytest"),
            ("/usr/local/bin/pytest -q", "pytest"),
            (r"C:\venv\Scripts\pytest.exe -q", "pytest"),
            ("vitest run", "vitest"),
            ("jest --watchAll=false", "jest"),
            ("ruff check .", "ruff"),
            ("mypy research/", "mypy"),
            ("eslint src/", "eslint"),
            ("tsc --noEmit", "tsc"),
            ("uvicorn app:app --reload", "uvicorn"),
            ("vite --port 5173", "vite"),
            ("python -m unittest", "python -m unittest"),
            ("python3 -m pytest -q", "python3 -m pytest"),
            ("python.exe -m venv .venv", "python -m venv"),
        ]
        with tempfile.TemporaryDirectory() as td:
            for cmd, expected_prefix in allowed_cases:
                self.assertEqual(
                    self.te.extract_permission_prefix(cmd),
                    expected_prefix,
                    f"Unexpected prefix for {cmd!r}",
                )
                registered = self.te.allow_prefix_for_session(td, cmd)
                self.assertEqual(
                    registered,
                    expected_prefix,
                    f"Expected allow_prefix_for_session to return {expected_prefix!r} for {cmd!r}",
                )
                self.assertTrue(
                    self.te.is_session_allowed("powershell", cmd, cwd=td),
                    f"Expected {cmd!r} to be session-allowed",
                )

    def test_allow_prefix_for_session_passes_shell_kind(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with patch.object(
                self.te,
                "assess_terminal_command",
                wraps=self.te.assess_terminal_command,
            ) as mock_assess:
                pref = self.te.allow_prefix_for_session(
                    td, "pytest -q", shell_kind="cmd"
                )
            self.assertEqual(pref, "pytest")
            mock_assess.assert_called_once_with("cmd", "pytest -q", cwd=td)

            with tempfile.TemporaryDirectory() as td2:
                allowed_python_subcommands = [
                    ("python -m pytest -q", "python -m pytest"),
                    ("python3 -m unittest discover -s tests", "python3 -m unittest"),
                    ("python.exe -m pytest tests/", "python -m pytest"),
                    (
                        '"C:\\Program Files\\Python312\\python.exe" -m pytest -q',
                        "python -m pytest",
                    ),
                    ("PY.EXE -m unittest", "py -m unittest"),
                ]
                for cmd, expected_pref in allowed_python_subcommands:
                    self.assertEqual(
                        self.te.extract_permission_prefix(cmd), expected_pref
                    )
                    self.assertEqual(
                        self.te.allow_prefix_for_session(td2, cmd), expected_pref
                    )
                    tier, _ = self.te.assess_terminal_command(
                        "powershell", cmd, cwd=td2
                    )
                    self.assertEqual(tier, "session_allowed")


if __name__ == "__main__":
    unittest.main()
