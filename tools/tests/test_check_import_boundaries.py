#!/usr/bin/env python3
"""Unit tests and negative controls for tools/check_import_boundaries.py and package boundaries."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401

from tools import check_import_boundaries  # noqa: E402


class TestImportBoundariesVerifier(unittest.TestCase):
    """Positive and negative controls for the stdlib AST import boundary checker."""

    def test_frozen_corpus_is_data_but_adjacent_tools_remain_checked(self) -> None:
        with self._make_repo(
            {
                "tools/corpus/frozen_snapshot/old.py": "import sys\nsys.path.insert(0, '.')\n",
                "tools/corpus/active.py": "import sys\nsys.path.insert(0, '.')\n",
            }
        ) as tmp:
            passed, violations, _ = (
                check_import_boundaries.check_repo_import_boundaries(Path(tmp))
            )
            self.assertFalse(passed)
            self.assertEqual(
                [v.rel_path for v in violations], ["tools/corpus/active.py"]
            )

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

    def test_protected_tool_files_matches_trust_root_registry(self) -> None:
        from tools import check_trust_root

        expected = frozenset(
            p
            for p in check_trust_root.PROTECTED_TRUST_ROOT_FILES
            if p.startswith("tools/") and not p.endswith("/")
        )
        self.assertEqual(check_import_boundaries.PROTECTED_TOOL_FILES, expected)
        self.assertIn(
            "tools/hash_utils.py", check_import_boundaries.PROTECTED_TOOL_FILES
        )

    def test_negative_control_rejects_sys_path_extend_clear_slice_and_tools_tests(
        self,
    ) -> None:
        with self._make_repo(
            {
                "tools/tests/_bootstrap.py": "import sys\nsys.path.insert(0, '.')\n",
                "tools/tests/test_bad_insert.py": "import sys\nsys.path.insert(0, '.')\n",
                "tools/bad_slice.py": "import sys\nsys.path[:0] = ['.']\n",
                "tools/bad_extend.py": "import sys\nsys.path.extend(['.'])\n",
                "tools/bad_clear.py": "import sys\nsys.path.clear()\n",
                "tools/bad_iadd.py": "import sys\nsys.path += ['.']\n",
                "tools/bad_del.py": "import sys\ndel sys.path[:]\n",
            }
        ) as tmp:
            passed, violations, _ = (
                check_import_boundaries.check_repo_import_boundaries(Path(tmp))
            )
            self.assertFalse(passed)
            by_file = {v.rel_path: v for v in violations}
            self.assertNotIn("tools/tests/_bootstrap.py", by_file)
            for bad_file in (
                "tools/tests/test_bad_insert.py",
                "tools/bad_slice.py",
                "tools/bad_extend.py",
                "tools/bad_clear.py",
                "tools/bad_iadd.py",
                "tools/bad_del.py",
            ):
                self.assertIn(bad_file, by_file, f"Expected violation for {bad_file}")
                self.assertEqual(by_file[bad_file].rule, "NO_SYS_PATH_MUTATION")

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

    def test_negative_control_rejects_bare_sibling_imports(self) -> None:
        with self._make_repo(
            {
                "research/alpha.py": "VALUE = 1\n",
                "research/beta.py": (
                    "import alpha\n"
                    "from alpha import VALUE\n"
                    "assert VALUE == 1 and alpha is not None\n"
                ),
            }
        ) as tmp:
            passed, violations, _ = (
                check_import_boundaries.check_repo_import_boundaries(Path(tmp))
            )
            self.assertFalse(passed)
            rules = [v.rule for v in violations]
            self.assertEqual(
                rules,
                ["NO_BARE_SIBLING_IMPORT", "NO_BARE_SIBLING_IMPORT"],
            )
            self.assertEqual([v.lineno for v in violations], [1, 2])
            self.assertEqual(check_import_boundaries.main(["--repo-root", tmp]), 1)

    def test_allows_canonical_and_relative_research_imports(self) -> None:
        with self._make_repo(
            {
                "research/leaf.py": "X = 42\n",
                "research/consumer_abs.py": "from research.leaf import X\nassert X == 42\n",
                "research/consumer_rel.py": "from .leaf import X\nassert X == 42\n",
            }
        ) as tmp:
            passed, violations, _ = (
                check_import_boundaries.check_repo_import_boundaries(Path(tmp))
            )
            self.assertTrue(passed, violations)
            self.assertEqual(violations, [])

    def test_negative_control_rejects_top_level_and_lazy_intra_research_cycles(
        self,
    ) -> None:
        with self._make_repo(
            {
                "research/mod_a.py": (
                    "from research import mod_b\ndef use_b():\n    return mod_b\n"
                ),
                "research/mod_b.py": (
                    "def lazy_back_edge():\n"
                    "    from research import mod_a\n"
                    "    return mod_a\n"
                ),
            }
        ) as tmp:
            passed, violations, _ = (
                check_import_boundaries.check_repo_import_boundaries(Path(tmp))
            )
            self.assertFalse(passed)
            self.assertEqual(len(violations), 1)
            self.assertEqual(violations[0].rule, "NO_INTRA_RESEARCH_CYCLE")
            self.assertIn("research.mod_a", violations[0].message)
            self.assertIn("research.mod_b", violations[0].message)
            self.assertEqual(check_import_boundaries.main(["--repo-root", tmp]), 1)

    def test_allows_acyclic_multi_module_research_dag(self) -> None:
        with self._make_repo(
            {
                "research/leaf.py": "TOKEN = 'ok'\n",
                "research/mid.py": "from research.leaf import TOKEN\n",
                "research/top.py": (
                    "from research.leaf import TOKEN\n"
                    "from research.mid import TOKEN as MID_TOKEN\n"
                    "assert TOKEN == MID_TOKEN\n"
                ),
            }
        ) as tmp:
            passed, violations, _ = (
                check_import_boundaries.check_repo_import_boundaries(Path(tmp))
            )
            self.assertTrue(passed, violations)
            self.assertEqual(violations, [])

    def test_negative_control_rejects_module_size_ratchet_violation(self) -> None:
        oversized = "\n".join(f"x_{i} = {i}" for i in range(1505)) + "\n"
        with self._make_repo({"research/too_big.py": oversized}) as tmp:
            passed, violations, _ = (
                check_import_boundaries.check_repo_import_boundaries(Path(tmp))
            )
            self.assertFalse(passed)
            self.assertEqual(len(violations), 1)
            self.assertEqual(violations[0].rule, "MODULE_SIZE_RATCHET")
            self.assertEqual(violations[0].rel_path, "research/too_big.py")

    def test_negative_control_rejects_legacy_ratchet_growth(self) -> None:
        big_legacy = "\n".join(f"y_{i} = {i}" for i in range(60)) + "\n"
        with self._make_repo({"research/legacy_mod.py": big_legacy}) as tmp:
            passed, violations, _ = (
                check_import_boundaries.check_repo_import_boundaries(
                    Path(tmp),
                    size_ratchet={"research/legacy_mod.py": 50},
                    max_research_loc=20,
                )
            )
            self.assertFalse(passed)
            self.assertEqual(len(violations), 1)
            self.assertEqual(violations[0].rule, "MODULE_SIZE_RATCHET")

            # Within ratchet ceiling passes
            passed_ok, violations_ok, _ = (
                check_import_boundaries.check_repo_import_boundaries(
                    Path(tmp),
                    size_ratchet={"research/legacy_mod.py": 65},
                    max_research_loc=20,
                )
            )
            self.assertTrue(passed_ok, violations_ok)
            self.assertEqual(violations_ok, [])

    def test_negative_control_rejects_stale_ratchet_headroom(self) -> None:
        shrunk_legacy = "\n".join(f"z_{i} = {i}" for i in range(60)) + "\n"
        with self._make_repo({"research/legacy_mod.py": shrunk_legacy}) as tmp:
            # More than MAX_RATCHET_HEADROOM_LOC (20) below ceiling must fail
            passed, violations, _ = (
                check_import_boundaries.check_repo_import_boundaries(
                    Path(tmp),
                    size_ratchet={"research/legacy_mod.py": 81},
                    max_research_loc=20,
                )
            )
            self.assertFalse(passed)
            self.assertEqual(len(violations), 1)
            self.assertEqual(violations[0].rule, "STALE_RATCHET_HEADROOM")
            self.assertEqual(violations[0].rel_path, "research/legacy_mod.py")

            # Exactly MAX_RATCHET_HEADROOM_LOC (20) below ceiling is allowed
            passed_edge, violations_edge, _ = (
                check_import_boundaries.check_repo_import_boundaries(
                    Path(tmp),
                    size_ratchet={"research/legacy_mod.py": 80},
                    max_research_loc=20,
                )
            )
            self.assertTrue(passed_edge, violations_edge)
            self.assertEqual(violations_edge, [])

    def test_negative_control_rejects_ratcheted_entry_at_or_below_default_cap(
        self,
    ) -> None:
        at_cap = "\n".join(f"a_{i} = {i}" for i in range(20)) + "\n"
        below_cap = "\n".join(f"b_{i} = {i}" for i in range(15)) + "\n"
        with self._make_repo(
            {
                "research/at_cap.py": at_cap,
                "research/below_cap.py": below_cap,
            }
        ) as tmp:
            passed, violations, _ = (
                check_import_boundaries.check_repo_import_boundaries(
                    Path(tmp),
                    size_ratchet={
                        "research/at_cap.py": 25,
                        "research/below_cap.py": 25,
                    },
                    max_research_loc=20,
                )
            )
            self.assertFalse(passed)
            by_file = {v.rel_path: v for v in violations}
            self.assertEqual(
                set(by_file.keys()),
                {"research/at_cap.py", "research/below_cap.py"},
            )
            self.assertEqual(
                by_file["research/at_cap.py"].rule, "STALE_RATCHET_HEADROOM"
            )
            self.assertEqual(
                by_file["research/below_cap.py"].rule, "STALE_RATCHET_HEADROOM"
            )

    def test_live_legacy_ratchet_has_zero_unburned_headroom(self) -> None:
        for rel_path, cap in check_import_boundaries.LEGACY_MODULE_SIZE_RATCHET.items():
            file_path = REPO_ROOT / rel_path
            self.assertTrue(
                file_path.is_file(),
                f"Ratcheted file {rel_path} does not exist",
            )
            loc = len(
                file_path.read_text(encoding="utf-8", errors="replace").splitlines()
            )
            self.assertGreater(
                loc,
                check_import_boundaries.DEFAULT_MAX_RESEARCH_MODULE_LOC,
                f"Ratcheted file {rel_path} ({loc} LOC) is at or below default ceiling",
            )
            self.assertEqual(
                cap - loc,
                0,
                f"Ratcheted file {rel_path} has {cap - loc} LOC of unburned headroom",
            )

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
            for script in (
                "research/pai.py",
                "research/hugur.py",
                "research/conformance.py",
                "research/pai_setup.py",
            ):
                proc = self._run_clean_subprocess([script, "--help"])
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"Failed direct script {script} --help:\n{proc.stderr}",
                )

        with self.subTest("decomposed_wave1_to_wave3_facades"):
            proc = self._run_clean_subprocess(
                [
                    "-c",
                    (
                        "from research import ("
                        "cloud_ai, local_sidecars, mcp_hub, model_hub, "
                        "conformance, local_rag, skill_learner, conversation_dag, "
                        "pai_setup, humanizer_engine, graph_bridge"
                        ")"
                    ),
                ]
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"Failed clean import of decomposed facades:\n{proc.stderr}",
            )


if __name__ == "__main__":
    unittest.main()
