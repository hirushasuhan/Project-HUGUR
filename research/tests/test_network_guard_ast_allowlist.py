"""
Policy Test: Network Guard AST Allow-List Enforcement (Air-Gap & SSRF Defense-in-Depth)

Modeled on research/tests/test_ctypes_allowlist.py.
Scans all non-test Python files under `research/` and `desktop/` and blocks:
  1. Direct `urllib.request.urlopen` / `urllib.request.urlretrieve` calls.
  2. Unguarded `urllib.request.build_opener(...)` calls lacking an approved redirect
     guard handler (`NoRedirect`, `GuardedRedirect`, `GuardedRedirectHandler`, etc.).
  3. Direct `http.client.HTTPConnection` / `http.client.HTTPSConnection` calls.
  4. Unauthorized raw `socket` network calls (`socket`, `create_connection`,
     `create_server`, `getaddrinfo`, `gethostbyname`, `gethostbyname_ex`,
     `gethostbyaddr`, `getfqdn`, `socketpair`).

`research/net_guard.py` is the canonical outbound guard module and is exempt.
Every grandfathered legacy call site below is explicitly audited by repo-relative
file path and reason; any new entry requires security review.
"""

from __future__ import annotations

import ast
import os
import tempfile
import unittest
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent

SCAN_SUBDIRS: tuple[str, ...] = ("research", "desktop")
EXEMPT_MODULES: frozenset[str] = frozenset({"research/net_guard.py"})

# Recognized redirect guard handler class names accepted inside urllib.request.build_opener(...)
APPROVED_REDIRECT_GUARDS: frozenset[str] = frozenset(
    {
        "NoRedirect",
        "_NoRedirect",
        "GuardedRedirect",
        "_GuardedRedirect",
        "GuardedRedirectHandler",
        "_LoopbackOnlyRedirectHandler",
        "_SafeProvisionRedirectHandler",
        "_PinnedReleaseRedirectHandler",
    }
)

# Raw socket network APIs subject to allowlist enforcement
RAW_SOCKET_CALLS: frozenset[str] = frozenset(
    {
        "socket",
        "create_connection",
        "create_server",
        "getaddrinfo",
        "gethostbyname",
        "gethostbyname_ex",
        "gethostbyaddr",
        "getfqdn",
        "socketpair",
    }
)

# Audited legacy allowlists (repo-relative POSIX path -> security audit reason).
# Adding any new entry requires security review. Prefer research/net_guard.py
# (net_guard.guarded_urlopen, net_guard.validate_url, net_guard.NoRedirect,
# or net_guard.GuardedRedirect) for all new or refactored code.
APPROVED_URLLIB_OPEN_MODULES: dict[str, str] = {
    "research/_humanizer_engine_pkg/text_utils.py": "Legacy local Ollama logprob probe split from research/humanizer_engine.py (audited; out of scope for targeted migration).",
    "research/measure_cold_profile.py": "Standalone local Ollama cold-start benchmark helper.",
    "research/_pai_pkg/doctor.py": "Legacy CLI local Ollama doctor health probe split from research/pai.py (audited; out of scope for targeted migration).",
    "research/_pai_pkg/runtime.py": "Legacy CLI local Ollama inference/runtime requests split from research/pai.py (audited; out of scope for targeted migration).",
    "desktop/desktop_launcher.py": "Localhost desktop bridge startup/health probes.",
}

APPROVED_UNGUARDED_OPENER_MODULES: dict[str, str] = {
    "research/_local_sidecars_pkg/inference.py": "Legacy loopback llama-server sidecar proxy-bypass openers split from research/local_sidecars.py (audited; out of scope for targeted migration).",
    "research/service_manager.py": "Legacy loopback Ollama service health/API openers (audited; out of scope for targeted migration).",
}

APPROVED_HTTP_CLIENT_MODULES: dict[str, str] = {}

APPROVED_SOCKET_MODULES: dict[str, str] = {
    "research/cli_server.py": "Loopback 127.0.0.1 TCP readiness probe for local desktop bridge lifecycle CLI.",
    "research/raw_http.py": "IP-pinned raw HTTP/HTTPS transport executed strictly after net_guard.validate_url.",
    "research/reasoner.py": "Local LLM reasoner host address check for loopback/private model endpoints.",
    "research/run_m2a_matrix.py": "Adversarial M2a sandbox containment matrix loopback listener/probe.",
    "research/sandbox_linux.py": "Linux Bubblewrap sandbox boundary probe ephemeral loopback listener.",
    "research/sandbox_win32.py": "Win32 AppContainer sandbox boundary probe ephemeral loopback listener.",
    "research/terminal_executor.py": "Loopback TCP port readiness probe (_probe_tcp_open restricted to 127.0.0.1).",
    "desktop/bridge_server.py": "Ephemeral 127.0.0.1 port selection for local bridge HTTP server.",
    "desktop/bridge/openai_local.py": "Loopback 127.0.0.1 port bind/availability probe for local OpenAI-compatible HTTP server.",
    "desktop/platform_ops.py": "Loopback-only TCP port release probe (is_ollama_port_open restricted to 127.0.0.1/::1/localhost).",
}

ALLOWLIST_BY_CATEGORY: dict[str, dict[str, str]] = {
    "urllib.request.urlopen": APPROVED_URLLIB_OPEN_MODULES,
    "unguarded urllib.request.build_opener": APPROVED_UNGUARDED_OPENER_MODULES,
    "http.client connection": APPROVED_HTTP_CLIENT_MODULES,
    "socket network call": APPROVED_SOCKET_MODULES,
}


@dataclass(frozen=True)
class NetworkAstViolation:
    rel_path: str
    lineno: int
    category: str
    call_expr: str

    def format_message(self) -> str:
        return (
            f"{self.rel_path}:{self.lineno}: unauthorized {self.category} "
            f"({self.call_expr}) — route outbound HTTP/socket calls through "
            f"research/net_guard.py (net_guard.guarded_urlopen, net_guard.validate_url, "
            f"net_guard.NoRedirect, or net_guard.GuardedRedirect)."
        )


def _attr_chain(node: ast.AST) -> tuple[str, ...] | None:
    """Return dotted attribute chain for Name/Attribute nodes, or None for dynamic expressions."""
    parts: list[str] = []
    cur: ast.AST = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        parts.reverse()
        return tuple(parts)
    return None


def _collect_import_bindings(
    tree: ast.AST,
) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    """
    Collect local module and symbol bindings from import statements.
    Returns:
      - module_aliases: local_name -> canonical_module (e.g. {'ur': 'urllib.request', 'urllib': 'urllib'})
      - symbol_aliases: local_name -> (canonical_module, symbol_name)
    """
    module_aliases: dict[str, str] = {}
    symbol_aliases: dict[str, tuple[str, str]] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                if alias.asname:
                    module_aliases[alias.asname] = name
                else:
                    top = name.split(".", 1)[0]
                    module_aliases[top] = top
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for alias in node.names:
                if alias.name == "*":
                    continue
                local = alias.asname or alias.name
                full = f"{mod}.{alias.name}" if mod else alias.name
                if full in ("urllib.request", "http.client", "socket"):
                    module_aliases[local] = full
                else:
                    symbol_aliases[local] = (mod, alias.name)

    return module_aliases, symbol_aliases


def _resolve_call_target(
    func_node: ast.AST,
    module_aliases: dict[str, str],
    symbol_aliases: dict[str, tuple[str, str]],
) -> tuple[str, str] | None:
    """Resolve a Call.func AST node to (canonical_module, symbol_name) if statically determinable."""
    chain = _attr_chain(func_node)
    if not chain:
        return None
    if len(chain) == 1:
        return symbol_aliases.get(chain[0])
    head = chain[0]
    rest = chain[1:]
    if head in module_aliases:
        canonical = module_aliases[head]
        full_parts = tuple(canonical.split(".")) + rest
        return (".".join(full_parts[:-1]), full_parts[-1])
    return None


def _opener_has_redirect_guard(call_node: ast.Call) -> bool:
    """Return True if build_opener(...) includes a recognized redirect guard handler argument."""
    for arg in call_node.args:
        target = arg.func if isinstance(arg, ast.Call) else arg
        chain = _attr_chain(target)
        if chain and chain[-1] in APPROVED_REDIRECT_GUARDS:
            return True
    return False


def scan_python_source(
    source: str,
    rel_path: str,
    *,
    allowlists: dict[str, dict[str, str]] | None = None,
) -> list[NetworkAstViolation]:
    """Scan a single Python source string for unauthorized raw network calls."""
    norm_path = rel_path.replace("\\", "/")
    if norm_path in EXEMPT_MODULES:
        return []

    active_allowlists = ALLOWLIST_BY_CATEGORY if allowlists is None else allowlists
    tree = ast.parse(source, filename=norm_path)
    module_aliases, symbol_aliases = _collect_import_bindings(tree)
    violations: list[NetworkAstViolation] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        resolved = _resolve_call_target(node.func, module_aliases, symbol_aliases)
        if not resolved:
            continue
        mod, sym = resolved
        category: str | None = None

        if mod == "urllib.request" and sym in ("urlopen", "urlretrieve"):
            category = "urllib.request.urlopen"
        elif mod == "urllib.request" and sym == "build_opener":
            if not _opener_has_redirect_guard(node):
                category = "unguarded urllib.request.build_opener"
        elif mod == "http.client" and sym in ("HTTPConnection", "HTTPSConnection"):
            category = "http.client connection"
        elif mod == "socket" and sym in RAW_SOCKET_CALLS:
            category = "socket network call"

        if category is None:
            continue

        approved = active_allowlists.get(category, {})
        if norm_path in approved:
            continue

        try:
            call_expr = ast.unparse(node)
        except Exception:
            call_expr = f"{mod}.{sym}(...)"
        violations.append(
            NetworkAstViolation(
                rel_path=norm_path,
                lineno=getattr(node, "lineno", 0),
                category=category,
                call_expr=call_expr[:140],
            )
        )

    violations.sort(key=lambda v: (v.rel_path, v.lineno, v.category))
    return violations


def scan_repository(
    repo_root: Path,
    *,
    subdirs: Sequence[str] = SCAN_SUBDIRS,
    allowlists: dict[str, dict[str, str]] | None = None,
) -> list[NetworkAstViolation]:
    """Scan all non-test Python files under the given repo subdirectories."""
    violations: list[NetworkAstViolation] = []
    for subdir in subdirs:
        base = repo_root / subdir
        if not base.is_dir():
            continue
        for root, dirs, files in os.walk(base):
            rel_root_parts = Path(root).relative_to(repo_root).parts
            if (
                "tests" in rel_root_parts
                or "__pycache__" in rel_root_parts
                or ".git" in rel_root_parts
            ):
                dirs[:] = []
                continue
            dirs[:] = sorted(
                d
                for d in dirs
                if d not in ("tests", "__pycache__", ".git", "target", "node_modules")
            )
            for fname in sorted(files):
                if not fname.endswith(".py") or fname.startswith("test_"):
                    continue
                fpath = Path(root) / fname
                rel_path = fpath.relative_to(repo_root).as_posix()
                try:
                    src = fpath.read_text(encoding="utf-8")
                except Exception:
                    continue
                violations.extend(
                    scan_python_source(src, rel_path, allowlists=allowlists)
                )
    return violations


class TestNetworkGuardAstAllowlist(unittest.TestCase):
    """PR CI AST gate enforcing net_guard usage across research/ and desktop/."""

    def test_no_unauthorized_raw_network_calls_in_research_and_desktop(self) -> None:
        violations = scan_repository(REPO_ROOT)
        formatted = "\n".join(v.format_message() for v in violations)
        self.assertEqual(
            violations,
            [],
            "Unauthorized raw network calls detected outside research/net_guard.py and the "
            "audited allowlist:\n" + formatted,
        )

    def test_allowlist_entries_reference_existing_files_with_reasons(self) -> None:
        for category, mapping in ALLOWLIST_BY_CATEGORY.items():
            for rel_path, reason in mapping.items():
                self.assertTrue(
                    (REPO_ROOT / rel_path).is_file(),
                    f"Stale allowlist entry in {category}: {rel_path} does not exist",
                )
                self.assertTrue(
                    isinstance(reason, str) and len(reason.strip()) >= 10,
                    f"Allowlist entry {rel_path} in {category} must include an audit reason",
                )

    def test_terminal_executor_and_pai_setup_not_in_unguarded_opener_allowlist(
        self,
    ) -> None:
        self.assertNotIn(
            "research/terminal_executor.py", APPROVED_UNGUARDED_OPENER_MODULES
        )
        self.assertNotIn("research/pai_setup.py", APPROVED_UNGUARDED_OPENER_MODULES)

    def test_bridge_server_not_in_urllib_open_allowlist(self) -> None:
        self.assertNotIn("desktop/bridge_server.py", APPROVED_URLLIB_OPEN_MODULES)

    def test_fixture_rejects_unapproved_urllib_urlopen(self) -> None:
        samples = [
            "import urllib.request\nurllib.request.urlopen('https://example.com')\n",
            "import urllib.request as ur\nur.urlopen('https://example.com')\n",
            "from urllib.request import urlopen\nurlopen('https://example.com')\n",
            "import urllib\nurllib.request.urlretrieve('https://example.com/a', 'a')\n",
        ]
        for idx, src in enumerate(samples):
            with self.subTest(sample=idx):
                violations = scan_python_source(src, "research/unapproved_demo.py")
                self.assertEqual(len(violations), 1)
                self.assertEqual(violations[0].category, "urllib.request.urlopen")
                self.assertIn(
                    "research/unapproved_demo.py", violations[0].format_message()
                )
                self.assertIn("net_guard", violations[0].format_message())

    def test_fixture_rejects_unguarded_build_opener_and_allows_guarded_opener(
        self,
    ) -> None:
        bad_samples = [
            "import urllib.request\nurllib.request.build_opener()\n",
            "import urllib.request\nurllib.request.build_opener(urllib.request.ProxyHandler({}))\n",
            "from urllib.request import build_opener, ProxyHandler\nbuild_opener(ProxyHandler({}))\n",
        ]
        for idx, src in enumerate(bad_samples):
            with self.subTest(bad_sample=idx):
                violations = scan_python_source(src, "research/unapproved_opener.py")
                self.assertEqual(len(violations), 1)
                self.assertEqual(
                    violations[0].category, "unguarded urllib.request.build_opener"
                )
                self.assertIn("net_guard", violations[0].format_message())

        good_samples = [
            "import urllib.request, net_guard\nurllib.request.build_opener(urllib.request.ProxyHandler({}), net_guard.NoRedirect())\n",
            "import urllib.request\nfrom net_guard import GuardedRedirect\nurllib.request.build_opener(GuardedRedirect())\n",
            "import net_guard\nnet_guard.guarded_urlopen('https://example.com')\n",
        ]
        for idx, src in enumerate(good_samples):
            with self.subTest(good_sample=idx):
                violations = scan_python_source(src, "research/approved_style.py")
                self.assertEqual(violations, [])

    def test_fixture_rejects_http_client_connections_but_allows_exception_imports(
        self,
    ) -> None:
        bad_samples = [
            "import http.client\nhttp.client.HTTPConnection('example.com', 80)\n",
            "import http.client as hc\nhc.HTTPSConnection('example.com', 443)\n",
            "from http.client import HTTPSConnection\nHTTPSConnection('example.com')\n",
        ]
        for idx, src in enumerate(bad_samples):
            with self.subTest(bad_sample=idx):
                violations = scan_python_source(
                    src, "desktop/unapproved_http_client.py"
                )
                self.assertEqual(len(violations), 1)
                self.assertEqual(violations[0].category, "http.client connection")
                self.assertIn(
                    "desktop/unapproved_http_client.py", violations[0].format_message()
                )

        exc_only = "import http.client\ntry:\n    pass\nexcept http.client.IncompleteRead:\n    pass\n"
        self.assertEqual(scan_python_source(exc_only, "research/exc_only.py"), [])

    def test_fixture_rejects_unapproved_socket_calls_in_temp_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            (tmp_root / "research").mkdir()
            (tmp_root / "desktop").mkdir()
            (tmp_root / "research" / "tests").mkdir()

            (tmp_root / "research" / "rogue_sock.py").write_text(
                "import socket\nsocket.create_connection(('example.com', 80), timeout=2)\n",
                encoding="utf-8",
            )
            (tmp_root / "desktop" / "rogue_raw.py").write_text(
                "from socket import socket as raw_sock\nraw_sock()\n",
                encoding="utf-8",
            )
            # Test files under research/tests/ must be ignored by the production scanner
            (tmp_root / "research" / "tests" / "test_ignored.py").write_text(
                "import urllib.request\nurllib.request.urlopen('http://127.0.0.1:8080')\n",
                encoding="utf-8",
            )

            violations = scan_repository(tmp_root)
            paths = [v.rel_path for v in violations]
            self.assertEqual(paths, ["research/rogue_sock.py", "desktop/rogue_raw.py"])
            self.assertTrue(
                all(v.category == "socket network call" for v in violations)
            )


if __name__ == "__main__":
    unittest.main()
