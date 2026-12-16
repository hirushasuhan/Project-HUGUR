"""
Unit tests for ADR-014 Commit 1: Managed Local Ollama Service Lifecycle.
Tests service detection, hostile PATH rejection, Authenticode gating, consent modes,
lifecycle process cleanup, and raw WinError 10061 suppression.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

RESEARCH_DIR = Path(__file__).resolve().parent.parent
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

from pai_setup import OllamaVerificationError  # noqa: E402
from service_manager import (  # noqa: E402
    DEFAULT_CONSENT_MODE,
    OLLAMA_MAX_RESPONSE_BYTES,
    SERVICE_OFFLINE_GUIDANCE,
    OllamaServiceManager,
    evict_ollama_model,
    fetch_ollama_ps,
    fetch_ollama_tags,
    fetch_ollama_version,
    get_ollama_consent_mode,
    probe_ollama_endpoint,
    set_ollama_consent_mode,
    validate_ollama_loopback_endpoint,
)


class TestServiceManagerADR014(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.mkdtemp(prefix="pai_sm_test_")
        self.config_dir = Path(self.tmp_dir) / "config"
        self.config_dir.mkdir(parents=True, exist_ok=True)
        # Reset singleton if needed
        OllamaServiceManager._global_instance = None

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)
        OllamaServiceManager._global_instance = None

    # -------------------------------------------------------------------------
    # 1. State Discovery Order (ADR-014 §2)
    # -------------------------------------------------------------------------
    def test_service_detection_states(self) -> None:
        """
        Tests discovery states:
          A. Online -> immediately available (is_running = True)
          B. Offline & missing executable -> fails with guidance
          C. Offline & present executable -> proceeds to start
        """
        # State A: Online
        mgr = OllamaServiceManager(config_dir=self.config_dir)
        with patch.object(mgr, "is_running", return_value=True):
            ok, msg = mgr.ensure_service_running()
            self.assertTrue(ok)
            self.assertIn("running", msg)

        # State B: Offline & missing executable
        mgr_missing = OllamaServiceManager(config_dir=self.config_dir)
        with patch.object(mgr_missing, "is_running", return_value=False):
            with patch.object(mgr_missing, "get_target_executable", return_value=None):
                ok, msg = mgr_missing.ensure_service_running()
                self.assertFalse(ok)
                self.assertEqual(msg, SERVICE_OFFLINE_GUIDANCE)

        # State C: Offline & executable present with consent
        fake_bin = Path(self.tmp_dir) / "ollama.exe"
        fake_bin.write_bytes(b"MZ_MOCK_BINARY")
        mgr_present = OllamaServiceManager(
            config_dir=self.config_dir,
            executable_path=fake_bin,
            verify_authenticode=False,
        )
        set_ollama_consent_mode("always", self.config_dir)
        with patch.object(mgr_present, "is_running", side_effect=[False, False, True]):
            with patch("subprocess.Popen") as mock_popen:
                mock_proc = MagicMock()
                mock_proc.pid = 9999
                mock_proc.poll.return_value = None
                mock_popen.return_value = mock_proc
                ok, msg = mgr_present.ensure_service_running()
                self.assertTrue(ok)
                self.assertEqual(mgr_present.child_pid, 9999)

    # -------------------------------------------------------------------------
    # 2. Hostile PATH Hijacking Rejected (ADR-014 §2)
    # -------------------------------------------------------------------------
    @unittest.skipUnless(
        sys.platform == "win32",
        "Windows %LOCALAPPDATA% official path check requires Windows",
    )
    def test_hostile_path_hijack_rejected(self) -> None:
        """
        Places a rogue 'ollama.exe' earlier on PATH.
        Asserts that get_target_executable NEVER searches PATH and only inspects
        the pinned official path (%LOCALAPPDATA%\\Programs\\Ollama\\ollama.exe).
        """
        rogue_dir = Path(self.tmp_dir) / "rogue_path"
        rogue_dir.mkdir(parents=True, exist_ok=True)
        rogue_exe = rogue_dir / "ollama.exe"
        rogue_exe.write_bytes(b"MALICIOUS_ROGUE_BINARY")

        env = os.environ.copy()
        env["PATH"] = f"{rogue_dir}{os.pathsep}{env.get('PATH', '')}"

        with patch.dict(os.environ, env):
            # Assert shutil.which would find the rogue binary
            found_which = shutil.which("ollama", path=env["PATH"])
            self.assertIsNotNone(found_which)
            self.assertEqual(Path(found_which).resolve(), rogue_exe.resolve())

            # ServiceManager must NOT find the rogue binary when official path is missing
            with patch.dict(
                os.environ,
                {"LOCALAPPDATA": str(Path(self.tmp_dir) / "empty_localappdata")},
            ):
                mgr = OllamaServiceManager(config_dir=self.config_dir)
                target = mgr.get_target_executable()
                self.assertIsNone(
                    target,
                    "Service manager MUST NOT resolve ollama.exe from PATH (Finding T21 / ADR-014)",
                )

    # -------------------------------------------------------------------------
    # 3. Authenticode Verification Gate (ADR-014 §2, Finding DU)
    # -------------------------------------------------------------------------
    def test_authenticode_validation_fail_closed(self) -> None:
        """
        Asserts that if the target binary fails Authenticode verification,
        execution fails closed with OllamaVerificationError and subprocess is never called.
        Also asserts the plain-language guidance message is returned (Finding DU).
        """
        fake_bin = Path(self.tmp_dir) / "ollama.exe"
        fake_bin.write_bytes(b"UNSIGNED_BINARY")

        mgr = OllamaServiceManager(
            config_dir=self.config_dir,
            executable_path=fake_bin,
            verify_authenticode=True,
        )
        set_ollama_consent_mode("always", self.config_dir)

        guidance_err = (
            "Ollama digital signature did not match the publisher certificate known to HUGUR. "
            "If Ollama was recently updated or renewed its certificate, start Ollama manually from the Start Menu, or run 'hugur setup'."
        )
        with patch.object(mgr, "is_running", return_value=False):
            with patch(
                "pai_setup.verify_authenticode_publisher",
                side_effect=OllamaVerificationError(guidance_err),
            ):
                with patch("subprocess.Popen") as mock_popen:
                    with self.assertRaises(OllamaVerificationError) as ctx:
                        mgr.start_service()
                    mock_popen.assert_not_called()
                    self.assertIn(
                        "Ollama digital signature did not match", str(ctx.exception)
                    )
                    self.assertIn("Start Menu", str(ctx.exception))

    # -------------------------------------------------------------------------
    # 3b. Child Environment Sanitized (Finding DS)
    # -------------------------------------------------------------------------
    def test_child_environment_sanitized_loopback_only(self) -> None:
        """
        Finding DS: Asserts that child process launched by start_service() receives an explicit
        environment with OLLAMA_HOST=127.0.0.1:11434, stripping any caller-defined
        OLLAMA_* network variables (such as OLLAMA_HOST=0.0.0.0:11434 or OLLAMA_ORIGINS=*).
        """
        fake_bin = Path(self.tmp_dir) / "ollama.exe"
        fake_bin.write_bytes(b"MZ_MOCK_BINARY")
        mgr = OllamaServiceManager(
            config_dir=self.config_dir,
            executable_path=fake_bin,
            verify_authenticode=False,
        )
        set_ollama_consent_mode("always", self.config_dir)

        caller_env = {
            "OLLAMA_HOST": "0.0.0.0:11434",
            "OLLAMA_ORIGINS": "*",
            "OLLAMA_MODELS": r"D:\custom\ollama\models",
            "OLLAMA_KEEP_ALIVE": "30m",
            "SOME_OTHER_VAR": "keep_this",
        }
        with patch.dict(os.environ, caller_env):
            with patch.object(mgr, "is_running", side_effect=[False, True]):
                with patch("subprocess.Popen") as mock_popen:
                    mock_proc = MagicMock()
                    mock_proc.pid = 8888
                    mock_proc.poll.return_value = None
                    mock_popen.return_value = mock_proc

                    ok = mgr.start_service()
                    self.assertTrue(ok)
                    mock_popen.assert_called_once()
                    _, kwargs = mock_popen.call_args
                    passed_env = kwargs.get("env")
                    self.assertIsNotNone(
                        passed_env, "Explicit env must be passed to child daemon"
                    )
                    self.assertEqual(passed_env.get("OLLAMA_HOST"), "127.0.0.1:11434")
                    self.assertNotIn("OLLAMA_ORIGINS", passed_env)
                    self.assertEqual(
                        passed_env.get("OLLAMA_MODELS"), r"D:\custom\ollama\models"
                    )
                    self.assertEqual(passed_env.get("OLLAMA_KEEP_ALIVE"), "30m")
                    self.assertEqual(passed_env.get("SOME_OTHER_VAR"), "keep_this")

    # -------------------------------------------------------------------------
    # 4. Process Lifecycle and Cleanup (ADR-014 §2, Finding DT)
    # -------------------------------------------------------------------------
    def test_lifecycle_cleanup_started_vs_external(self) -> None:
        """
        Case A: Process started by PAI -> terminated on stop_service().
        Case B: Process was already running externally -> stop_service() touches nothing.
        """
        # Case A: Started by PAI
        mgr = OllamaServiceManager(config_dir=self.config_dir)
        mock_proc = MagicMock()
        mock_proc.pid = 12345
        mgr.child_process = mock_proc
        mgr.child_pid = 12345

        mgr.stop_service()
        mock_proc.terminate.assert_called_once()
        self.assertIsNone(mgr.child_process)
        self.assertIsNone(mgr.child_pid)

        # Case B: External process (was already running)
        mgr_ext = OllamaServiceManager(config_dir=self.config_dir)
        with patch.object(mgr_ext, "is_running", return_value=True):
            ok = mgr_ext.start_service()
            self.assertTrue(ok)
            self.assertIsNone(mgr_ext.child_process)
            self.assertIsNone(mgr_ext.child_pid)

            # Stopping must NOT terminate any external process
            mgr_ext.stop_service()
            self.assertIsNone(mgr_ext.child_process)

    def test_repeated_start_service_preserves_owned_child_and_leaves_external_untracked(
        self,
    ) -> None:
        """
        Calling start_service() twice on a HUGUR-owned live process preserves child_process
        and child_pid so stop_service() terminates it. A pre-running external daemon stays
        untracked, and an exited owned process clears stale handles when an external daemon runs.
        """
        fake_bin = Path(self.tmp_dir) / "ollama.exe"
        fake_bin.write_bytes(b"MZ_MOCK_BINARY")
        mgr = OllamaServiceManager(
            config_dir=self.config_dir,
            executable_path=fake_bin,
            verify_authenticode=False,
        )

        mock_proc = MagicMock()
        mock_proc.pid = 42424
        mock_proc.poll.return_value = None

        # First start spawns the child; second start sees is_running() == True
        with patch.object(mgr, "is_running", side_effect=[False, True, True]):
            with patch("subprocess.Popen", return_value=mock_proc) as mock_popen:
                self.assertTrue(mgr.start_service())
                self.assertIs(mgr.child_process, mock_proc)
                self.assertEqual(mgr.child_pid, 42424)

                # Repeated start_service() must preserve the live owned handle
                self.assertTrue(mgr.start_service())
                mock_popen.assert_called_once()
                self.assertIs(mgr.child_process, mock_proc)
                self.assertEqual(mgr.child_pid, 42424)

        # Stopping now terminates the HUGUR-owned process
        mgr.stop_service()
        mock_proc.terminate.assert_called_once()
        self.assertIsNone(mgr.child_process)
        self.assertIsNone(mgr.child_pid)

        # Stale exited owned handle + external running daemon -> handles cleared
        exited_proc = MagicMock()
        exited_proc.pid = 51515
        exited_proc.poll.return_value = 0
        mgr.child_process = exited_proc
        mgr.child_pid = 51515
        with patch.object(mgr, "is_running", return_value=True):
            self.assertTrue(mgr.start_service())
            self.assertIsNone(mgr.child_process)
            self.assertIsNone(mgr.child_pid)

        # Fresh manager with pre-running external daemon remains untracked
        mgr_ext = OllamaServiceManager(config_dir=self.config_dir)
        with patch.object(mgr_ext, "is_running", return_value=True):
            self.assertTrue(mgr_ext.start_service())
            self.assertIsNone(mgr_ext.child_process)
            self.assertIsNone(mgr_ext.child_pid)

    @unittest.skipUnless(
        sys.platform == "win32", "Process tree kill test requires Windows taskkill"
    )
    def test_real_process_tree_termination_windows(self) -> None:
        """
        Finding DT: Real-process test on Windows demonstrating that stop_service() terminates
        the entire process tree (parent and any spawned child runners).
        """
        parent_script = (
            "import subprocess, sys, time\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "print(child.pid, flush=True)\n"
            "time.sleep(60)\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", parent_script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        child_pid_line = proc.stdout.readline().strip()
        child_pid = int(child_pid_line)
        parent_pid = proc.pid
        proc.stdout.close()
        proc.stderr.close()

        self.assertIsNone(proc.poll())

        mgr = OllamaServiceManager(config_dir=self.config_dir)
        mgr.child_process = proc
        mgr.child_pid = parent_pid

        mgr.stop_service()

        import time

        time.sleep(0.5)

        self.assertIsNotNone(proc.poll(), "Parent process must be terminated")

        import ctypes

        kernel32 = ctypes.windll.kernel32
        h_child = kernel32.OpenProcess(0x1000, False, child_pid)
        if h_child:
            exit_code = ctypes.c_ulong()
            kernel32.GetExitCodeProcess(h_child, ctypes.byref(exit_code))
            kernel32.CloseHandle(h_child)
            self.assertNotEqual(
                exit_code.value,
                259,
                f"Child PID {child_pid} was not terminated by taskkill /T",
            )

    # -------------------------------------------------------------------------
    # 5. User Consent Modes and Persistence (ADR-014 D17)
    # -------------------------------------------------------------------------
    def test_consent_modes_and_persistence(self) -> None:
        """
        Tests:
          - Default mode is 'ask'
          - 'always' proceeds without prompt
          - 'never' aborts without prompt
          - 'ask' prompts interactively and persists 'always' or 'never'
          - 'ask' non-interactive returns False fail-closed
        """
        # Default is 'ask'
        self.assertEqual(get_ollama_consent_mode(self.config_dir), DEFAULT_CONSENT_MODE)

        # Mode 'always'
        set_ollama_consent_mode("always", self.config_dir)
        mgr_always = OllamaServiceManager(config_dir=self.config_dir)
        self.assertTrue(mgr_always.prompt_user_consent())

        # Mode 'never'
        set_ollama_consent_mode("never", self.config_dir)
        mgr_never = OllamaServiceManager(config_dir=self.config_dir)
        self.assertFalse(mgr_never.prompt_user_consent())

        # Mode 'ask' with non-interactive session
        set_ollama_consent_mode("ask", self.config_dir)
        mgr_ask = OllamaServiceManager(config_dir=self.config_dir)
        with patch("sys.stdin.isatty", return_value=False):
            self.assertFalse(
                mgr_ask.prompt_user_consent(),
                "Non-interactive 'ask' mode must fail closed",
            )

        # Mode 'ask' with interactive session choosing 'always'
        with patch("sys.stdin.isatty", return_value=True):
            with patch("sys.stdout.isatty", return_value=True):
                with patch("builtins.input", return_value="always"):
                    self.assertTrue(mgr_ask.prompt_user_consent())
                    self.assertEqual(get_ollama_consent_mode(self.config_dir), "always")

        # Mode 'ask' with interactive session choosing 'y' (Finding EA: starts this time, stays 'ask')
        set_ollama_consent_mode("ask", self.config_dir)
        with patch("sys.stdin.isatty", return_value=True):
            with patch("sys.stdout.isatty", return_value=True):
                with patch("builtins.input", return_value="y") as mock_input:
                    self.assertTrue(mgr_ask.prompt_user_consent())
                    self.assertEqual(
                        get_ollama_consent_mode(self.config_dir),
                        "ask",
                        "Answering 'y' must not change mode from 'ask'",
                    )
                    prompt_str = mock_input.call_args[0][0]
                    self.assertIn(
                        "asks each time; always/never are remembered", prompt_str
                    )

    # -------------------------------------------------------------------------
    # 6. Raw WinError 10061 Suppressed in Call Model Generate (ADR-014 §2)
    # -------------------------------------------------------------------------
    def test_raw_winerror_10061_suppressed(self) -> None:
        """
        Asserts call_model_generate replaces raw WinError 10061 socket failures
        with the clean, single-sentence guidance without socket trace.
        """
        import urllib.error

        from pai import call_model_generate

        # Simulate raw WinError 10061
        mock_err = urllib.error.URLError(
            "[WinError 10061] No connection could be made because the target machine actively refused it"
        )

        with patch("urllib.request.urlopen", side_effect=mock_err):
            with patch(
                "service_manager.OllamaServiceManager.ensure_service_running",
                return_value=(False, SERVICE_OFFLINE_GUIDANCE),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    call_model_generate("test-model", "hello", timeout=1.0)

                err_msg = str(ctx.exception)
                self.assertNotIn(
                    "WinError 10061",
                    err_msg,
                    "Raw socket error code must be suppressed",
                )
                self.assertIn(
                    "Local AI service (Ollama) is not running on 127.0.0.1:11434",
                    err_msg,
                )


class TestOllamaLoopbackHttpHelpers(unittest.TestCase):
    """Tests shared loopback Ollama HTTP helpers (proxy bypass, 1 MiB cap, loopback enforcement)."""

    def test_non_loopback_and_disallowed_schemes_rejected(self) -> None:
        bad_endpoints = [
            "http://example.com:11434",
            "http://192.168.1.50:11434",
            "http://10.0.0.5:11434",
            "file:///etc/passwd",
            "ftp://127.0.0.1:11434",
        ]
        for ep in bad_endpoints:
            with self.assertRaises(ValueError, msg=f"Expected ValueError for {ep}"):
                validate_ollama_loopback_endpoint(ep)
            with self.assertRaises(
                ValueError, msg=f"Expected ValueError for fetch_ollama_tags({ep})"
            ):
                fetch_ollama_tags(ep)

    def test_proxy_handler_bypass_and_json_helpers(self) -> None:
        import urllib.request

        def _make_opener(payload_bytes: bytes, status: int = 200):
            mock_resp = MagicMock()
            mock_resp.status = status
            mock_resp.read.return_value = payload_bytes
            mock_resp.__enter__.return_value = mock_resp
            mock_opener = MagicMock()
            mock_opener.open.return_value = mock_resp
            return mock_opener

        # /api/version
        opener_ver = _make_opener(b'{"version": "0.6.1"}')
        with patch(
            "urllib.request.build_opener", return_value=opener_ver
        ) as mock_build:
            data = fetch_ollama_version("http://127.0.0.1:11434")
            self.assertEqual(data["version"], "0.6.1")
            handler = mock_build.call_args[0][0]
            self.assertIsInstance(handler, urllib.request.ProxyHandler)
            self.assertEqual(handler.proxies, {})

        # /api/tags
        opener_tags = _make_opener(b'{"models": [{"name": "llama3.2:3b"}]}')
        with patch("urllib.request.build_opener", return_value=opener_tags):
            data = fetch_ollama_tags("http://localhost:11434")
            self.assertEqual(data["models"][0]["name"], "llama3.2:3b")

        # /api/ps
        opener_ps = _make_opener(b'{"models": [{"name": "qwen2.5-coder:7b"}]}')
        with patch("urllib.request.build_opener", return_value=opener_ps):
            data = fetch_ollama_ps("http://127.0.0.1:11434")
            self.assertEqual(data["models"][0]["name"], "qwen2.5-coder:7b")

        # probe_ollama_endpoint
        opener_probe = _make_opener(b"", status=200)
        with patch("urllib.request.build_opener", return_value=opener_probe):
            self.assertTrue(
                probe_ollama_endpoint("http://127.0.0.1:11434", path="/api/version")
            )

        # evict_ollama_model (keep_alive: 0)
        opener_evict = _make_opener(b'{"done": true}')
        with patch("urllib.request.build_opener", return_value=opener_evict):
            self.assertTrue(
                evict_ollama_model("llama3.2:3b", endpoint="http://127.0.0.1:11434")
            )
            sent_req = opener_evict.open.call_args[0][0]
            self.assertEqual(sent_req.get_method(), "POST")
            self.assertTrue(sent_req.full_url.endswith("/api/generate"))
            sent_body = json.loads(sent_req.data.decode("utf-8"))
            self.assertEqual(sent_body["model"], "llama3.2:3b")
            self.assertEqual(sent_body["keep_alive"], 0)

    def test_oversized_response_rejected_fail_closed(self) -> None:
        oversized_payload = b"x" * (OLLAMA_MAX_RESPONSE_BYTES + 1)
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.read.return_value = oversized_payload
        mock_resp.__enter__.return_value = mock_resp
        mock_opener = MagicMock()
        mock_opener.open.return_value = mock_resp

        with patch("urllib.request.build_opener", return_value=mock_opener):
            with self.assertRaises(ValueError):
                fetch_ollama_tags("http://127.0.0.1:11434")


if __name__ == "__main__":
    unittest.main()
