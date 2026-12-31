#!/usr/bin/env python3
"""Unit tests and negative controls for tools/check_import_boundaries.py and package boundaries."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import check_import_boundaries  # noqa: E402


class TestImportBoundariesVerifier(unittest.TestCase):
    """Positive and negative controls for the stdlib AST import boundary checker."""

    def _make_repo(self, files: dict[str, str]) -> tempfile.TemporaryDirectory[str]:
        td = tempfile.TemporaryDirectory(prefix="hugur-import-boundary-test-")
        root = Path(td.name)
        for rel, content in files.items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        return td

    def test_live_repository_passes_import_boundary_audit(self) -> None:
        passed, violations, scanned = (
            check_import_boundaries.check_repo_import_boundaries(REPO_ROOT)
        )
        self.assertGreater(scanned, 100)
        self.assertTrue(
            passed,
            "Live repository has import boundary violations:\n"
            + "\n".join(v.format() for v in violations),
        )
        self.assertEqual(violations, [])

    def test_negative_control_rejects_research_from_desktop_import(self) -> None:
        with self._make_repo(
            {
                "research/bad_layer.py": (
                    "from desktop import linux_portal\n"
                    "def fn():\n"
                    "    return linux_portal\n"
                ),
            }
        ) as tmp:
            passed, violations, _ = (
                check_import_boundaries.check_repo_import_boundaries(Path(tmp))
            )
            self.assertFalse(passed)
            self.assertEqual(len(violations), 1)
            self.assertEqual(violations[0].rel_path, "research/bad_layer.py")
            self.assertEqual(violations[0].lineno, 1)
            self.assertEqual(violations[0].rule, "NO_RESEARCH_TO_DESKTOP_IMPORT")
            self.assertEqual(check_import_boundaries.main(["--repo-root", tmp]), 1)

    def test_negative_control_rejects_research_import_desktop_submodule(self) -> None:
        with self._make_repo(
            {
                "research/bad_import.py": (
                    "def launch():\n"
                    "    import desktop.desktop_launcher\n"
                    "    return desktop.desktop_launcher\n"
                ),
            }
        ) as tmp:
            passed, violations, _ = (
                check_import_boundaries.check_repo_import_boundaries(Path(tmp))
            )
            self.assertFalse(passed)
            self.assertEqual(len(violations), 1)
            self.assertEqual(violations[0].rel_path, "research/bad_import.py")
            self.assertEqual(violations[0].lineno, 2)
            self.assertEqual(violations[0].rule, "NO_RESEARCH_TO_DESKTOP_IMPORT")

    def test_negative_control_rejects_sys_path_insert_and_append(self) -> None:
        with self._make_repo(
            {
                "research/bad_insert.py": (
                    "import sys\nsys.path.insert(0, '/tmp/evil')\n"
                ),
                "desktop/bad_append.py": ("import sys\nsys.path.append('/tmp/evil')\n"),
                "tests/test_bad_syspath.py": ("import sys\nsys.path.insert(0, '.')\n"),
            }
        ) as tmp:
            passed, violations, _ = (
                check_import_boundaries.check_repo_import_boundaries(Path(tmp))
            )
            self.assertFalse(passed)
            self.assertEqual(len(violations), 3)
            by_file = {v.rel_path: v for v in violations}
            self.assertEqual(
                by_file["research/bad_insert.py"].rule, "NO_SYS_PATH_MUTATION"
            )
            self.assertEqual(by_file["research/bad_insert.py"].lineno, 2)
            self.assertEqual(
                by_file["desktop/bad_append.py"].rule, "NO_SYS_PATH_MUTATION"
            )
            self.assertEqual(by_file["desktop/bad_append.py"].lineno, 2)
            self.assertEqual(
                by_file["tests/test_bad_syspath.py"].rule, "NO_SYS_PATH_MUTATION"
            )

    def test_allows_research_tests_importing_desktop_without_syspath(self) -> None:
        with self._make_repo(
            {
                "research/tests/test_ok.py": (
                    "from desktop import bridge_server\n"
                    "assert bridge_server is not None\n"
                ),
                "research/ok_mod.py": (
                    "from research import config\nassert config is not None\n"
                ),
            }
        ) as tmp:
            passed, violations, _ = (
                check_import_boundaries.check_repo_import_boundaries(Path(tmp))
            )
            self.assertTrue(passed)
            self.assertEqual(violations, [])
            self.assertEqual(check_import_boundaries.main(["--repo-root", tmp]), 0)

    def test_desktop_hook_registration_and_linux_portal_reexport(self) -> None:
        from desktop import linux_portal
        from research import desktop_hook, linux_binary_resolver

        # desktop.linux_portal must preserve public symbol exports from research
        self.assertIs(
            linux_portal.resolve_trusted_linux_binary_candidates,
            linux_binary_resolver.resolve_trusted_linux_binary_candidates,
        )
        self.assertIs(
            linux_portal._is_within_roots,
            linux_binary_resolver._is_within_roots,
        )

        # desktop_hook supports injectable callback without importing desktop
        called: list[bool] = []

        def fake_launcher(wait_for_exit: bool) -> tuple[bool, str]:
            called.append(wait_for_exit)
            return True, "hook-ok"

        prev = desktop_hook.get_desktop_launcher_hook()
        try:
            desktop_hook.register_desktop_launcher_hook(fake_launcher)
            ok, msg = desktop_hook.launch_desktop_app_via_boundary(wait_for_exit=True)
            self.assertTrue(ok)
            self.assertEqual(msg, "hook-ok")
            self.assertEqual(called, [True])
        finally:
            desktop_hook.register_desktop_launcher_hook(prev)

    def test_negative_control_rejects_unguarded_bare_sibling_imports(self) -> None:
        with self._make_repo(
            {
                "research/config.py": "VALUE = 1\n",
                "research/helper.py": "HELPER = 2\n",
                "research/bad_top.py": "import config\nfrom helper import HELPER\n",
                "research/bad_lazy.py": (
                    "def fn():\n    from config import VALUE\n    return VALUE\n"
                ),
                "research/bad_backwards_try.py": (
                    "try:\n"
                    "    from config import VALUE\n"
                    "except ImportError:\n"
                    "    from research.config import VALUE\n"
                ),
                "research/bad_swallow_try.py": (
                    "try:\n    import config\nexcept ImportError:\n    pass\n"
                ),
                "research/bad_truthy_pkg.py": (
                    "if __package__:\n    import config\nelse:\n    import config\n"
                ),
                "research/bad_mismatched_except.py": (
                    "try:\n"
                    "    from .config import VALUE\n"
                    "except ImportError:\n"
                    "    import helper\n"
                ),
            }
        ) as tmp:
            passed, violations, _ = (
                check_import_boundaries.check_repo_import_boundaries(Path(tmp))
            )
            self.assertFalse(passed)
            self.assertEqual(check_import_boundaries.main(["--repo-root", tmp]), 1)
            by_file: dict[str, list[check_import_boundaries.BoundaryViolation]] = {}
            for v in violations:
                self.assertEqual(v.rule, "NO_UNGUARDED_SIBLING_IMPORT")
                by_file.setdefault(v.rel_path, []).append(v)

            self.assertEqual(
                sorted(by_file.keys()),
                [
                    "research/bad_backwards_try.py",
                    "research/bad_lazy.py",
                    "research/bad_mismatched_except.py",
                    "research/bad_swallow_try.py",
                    "research/bad_top.py",
                    "research/bad_truthy_pkg.py",
                ],
            )
            self.assertEqual([v.lineno for v in by_file["research/bad_top.py"]], [1, 2])
            self.assertEqual([v.lineno for v in by_file["research/bad_lazy.py"]], [2])
            self.assertEqual(
                [v.lineno for v in by_file["research/bad_backwards_try.py"]], [2]
            )
            self.assertEqual(
                [v.lineno for v in by_file["research/bad_swallow_try.py"]], [2]
            )
            self.assertEqual(
                [v.lineno for v in by_file["research/bad_truthy_pkg.py"]], [2]
            )
            self.assertEqual(
                [v.lineno for v in by_file["research/bad_mismatched_except.py"]], [4]
            )

    def test_allows_guarded_sibling_imports_and_exempt_subdirs(self) -> None:
        with self._make_repo(
            {
                "research/config.py": "VALUE = 1\n",
                "research/ok_if_pkg.py": (
                    "if __package__:\n"
                    "    from .config import VALUE\n"
                    "else:\n"
                    "    from config import VALUE\n"
                ),
                "research/ok_if_pkg_eq.py": (
                    'if __package__ == "research":\n'
                    "    from research import config\n"
                    "else:\n"
                    "    import config\n"
                ),
                "research/ok_if_not_pkg.py": (
                    "if not __package__:\n"
                    "    import config\n"
                    "else:\n"
                    "    from . import config\n"
                ),
                "research/ok_try_pkg_first.py": (
                    "try:\n"
                    "    from research.config import VALUE\n"
                    "except ModuleNotFoundError:\n"
                    "    from config import VALUE\n"
                ),
                "research/ok_try_rel_first.py": (
                    "try:\n"
                    "    from . import config\n"
                    "except ImportError:\n"
                    "    import config\n"
                ),
                "research/tests/test_exempt.py": "import config\n",
                "research/eval_sets/frozen_exempt.py": "import config\n",
            }
        ) as tmp:
            passed, violations, _ = (
                check_import_boundaries.check_repo_import_boundaries(Path(tmp))
            )
            self.assertTrue(
                passed,
                "Unexpected violations:\n" + "\n".join(v.format() for v in violations),
            )
            self.assertEqual(violations, [])

    def _run_clean_subprocess(
        self, args: list[str], extra_env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [sys.executable, *args],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def test_clean_syspath_imports_and_direct_script_entrypoints(self) -> None:
        with self.subTest("bridge_server_and_research_updater"):
            proc = self._run_clean_subprocess(
                [
                    "-c",
                    "import desktop.bridge_server; from research.updater import Updater",
                ]
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"Failed to import desktop.bridge_server + research.updater:\n{proc.stderr}",
            )

        with self.subTest("service_manager_ollama_consent_roundtrip"):
            with tempfile.TemporaryDirectory(prefix="hugur-consent-test-") as td:
                code = (
                    "from research import service_manager; "
                    f"assert service_manager.get_ollama_consent_mode({td!r}) == 'ask'; "
                    f"service_manager.set_ollama_consent_mode('always', {td!r}); "
                    f"assert service_manager.get_ollama_consent_mode({td!r}) == 'always'"
                )
                proc = self._run_clean_subprocess(["-c", code])
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"Failed service_manager consent roundtrip:\n{proc.stderr}",
                )

        with self.subTest("research_pai_main_and_module_help"):
            proc = self._run_clean_subprocess(
                ["-c", "from research import pai; assert pai.main([]) == 0"]
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"Failed research.pai.main([]):\n{proc.stderr}",
            )
            proc_mod = self._run_clean_subprocess(["-m", "research.pai", "--help"])
            self.assertEqual(
                proc_mod.returncode,
                0,
                f"Failed python -m research.pai --help:\n{proc_mod.stderr}",
            )

        with self.subTest("research_shell_and_verify_loop_with_rust_flag"):
            proc = self._run_clean_subprocess(
                ["-c", "from research import shell, verify_loop"],
                extra_env={"PAI_USE_RUST_CORE": "1"},
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"Failed importing research.shell and research.verify_loop:\n{proc.stderr}",
            )

        with self.subTest("direct_script_entrypoints"):
            for script in ("research/pai.py", "research/hugur.py"):
                proc = self._run_clean_subprocess([script, "--help"])
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"Failed direct script {script} --help:\n{proc.stderr}",
                )


if __name__ == "__main__":
    unittest.main()
