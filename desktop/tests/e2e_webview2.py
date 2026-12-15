#!/usr/bin/env python3
"""
HUGUR Studio — Automated WebView2 / tauri-driver E2E Smoke Test Suite.

Runs deterministically on GitHub-hosted `windows-latest` runners without manual
display interaction. Verifies:
  1. `hugur-desktop.exe` launches cleanly and transitions from `splash` to `main`
     via `app_window_ready`.
  2. `window.__TAURI__` is undefined (`withGlobalTauri: false`).
  3. Bundled ES module IPC exercises `get_bridge_config` and `get_engine_status`.
  4. Authenticated loopback handshake to spawned `bridge_server.py` succeeds (HTTP 200).
  5. OpenUI runtime (`window.__HugurOpenUI`) parses under strict CSP (`script-src 'self'`)
     with zero `securitypolicyviolation` events.
  6. Clean teardown of `hugur-desktop.exe`, `tauri-driver`, and spawned `bridge_server.py`
     child processes so CI jobs never hang on exit.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional


REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_BINARY = REPO_ROOT / "desktop" / "src-tauri" / "target" / "debug" / "hugur-desktop.exe"


class WebDriverError(RuntimeError):
    """Raised when a W3C WebDriver request fails."""


class WebDriverClient:
    """Minimal stdlib-only W3C WebDriver client for tauri-driver / msedgedriver."""

    def __init__(self, base_url: str, timeout: float = 60.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session_id: Optional[str] = None

    def _request(self, method: str, path: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise WebDriverError(f"WebDriver {method} {path} failed (HTTP {exc.code}): {body}") from exc
        except Exception as exc:
            raise WebDriverError(f"WebDriver {method} {path} error: {exc}") from exc

    def create_session(self, binary_path: str) -> str:
        payload = {
            "capabilities": {
                "alwaysMatch": {
                    "tauri:options": {
                        "application": binary_path,
                    }
                }
            }
        }
        res = self._request("POST", "/session", payload)
        value = res.get("value", res)
        sid = value.get("sessionId") or res.get("sessionId")
        if not sid:
            raise WebDriverError(f"Missing sessionId in WebDriver response: {res}")
        self.session_id = str(sid)
        return self.session_id

    def create_attached_edge_session(self, debugger_address: str) -> str:
        payload = {
            "capabilities": {
                "alwaysMatch": {
                    "ms:edgeOptions": {
                        "debuggerAddress": debugger_address,
                    }
                }
            }
        }
        res = self._request("POST", "/session", payload)
        value = res.get("value", res)
        sid = value.get("sessionId") or res.get("sessionId")
        if not sid:
            raise WebDriverError(f"Missing sessionId in attached Edge WebDriver response: {res}")
        self.session_id = str(sid)
        return self.session_id

    def window_handles(self) -> List[str]:
        assert self.session_id is not None
        res = self._request("GET", f"/session/{self.session_id}/window/handles")
        val = res.get("value", [])
        return list(val) if isinstance(val, list) else []

    def switch_to_window(self, handle: str) -> None:
        assert self.session_id is not None
        self._request("POST", f"/session/{self.session_id}/window", {"handle": handle})

    def get_title(self) -> str:
        assert self.session_id is not None
        res = self._request("GET", f"/session/{self.session_id}/title")
        return str(res.get("value", ""))

    def execute_async_script(self, script: str, args: Optional[List[Any]] = None) -> Any:
        assert self.session_id is not None
        res = self._request(
            "POST",
            f"/session/{self.session_id}/execute/async",
            {"script": script, "args": args or []},
        )
        return res.get("value")

    def delete_session(self) -> None:
        if not self.session_id:
            return
        sid = self.session_id
        self.session_id = None
        try:
            self._request("DELETE", f"/session/{sid}")
        except Exception:
            pass


def wait_for_tcp_port(host: str, port: int, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.2)
    return False


def find_msedgedriver() -> Optional[str]:
    env_dir = os.environ.get("EDGEWEBDRIVER", "").strip()
    if env_dir:
        candidate = Path(env_dir) / "msedgedriver.exe"
        if candidate.is_file():
            return str(candidate)
        if Path(env_dir).is_file():
            return env_dir
    for name in ("msedgedriver.exe", "msedgedriver"):
        found = shutil.which(name)
        if found:
            return found
    return None


def cleanup_desktop_processes() -> None:
    """Ensure no orphaned hugur-desktop or bridge_server.py processes linger after E2E."""
    if sys.platform != "win32":
        return
    for image in ("hugur-desktop.exe", "tauri-driver.exe", "msedgedriver.exe", "msedgewebview2.exe"):
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/IM", image],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
        except Exception:
            pass
    # Terminate any child python bridge_server.py processes spawned during E2E
    ps_cmd = (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.CommandLine -like '*bridge_server.py*' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
    except Exception:
        pass


def wait_for_main_window_reveal(client: WebDriverClient, timeout: float = 35.0) -> str:
    """
    Poll WebDriver window handles until `splash` is dismissed and `main` is revealed
    (verifying `app_window_ready` executed).
    """
    deadline = time.monotonic() + timeout
    last_titles: List[str] = []
    last_error: str = ""
    while time.monotonic() < deadline:
        try:
            handles = client.window_handles()
            titles: List[str] = []
            main_handle: Optional[str] = None
            splash_present = False
            for h in handles:
                try:
                    client.switch_to_window(h)
                    title = client.get_title()
                    titles.append(title)
                    if "Starting HUGUR Studio" in title:
                        splash_present = True
                    elif "HUGUR Studio" in title:
                        main_handle = h
                except Exception as exc:
                    last_error = str(exc)
                    continue
            last_titles = titles
            if main_handle and not splash_present:
                client.switch_to_window(main_handle)
                return main_handle
        except Exception as exc:
            last_error = str(exc)
        time.sleep(0.5)
    raise AssertionError(
        f"Timed out waiting for splash dismissal and main window reveal "
        f"(last_titles={last_titles}, last_error={last_error})"
    )


E2E_VERIFICATION_SCRIPT = r"""
const done = arguments[arguments.length - 1];
(async () => {
  try {
    // Wait briefly for ES module hooks and lazy-load OpenUI bundle under strict CSP
    if (window.HugurOpenUIHost && typeof window.HugurOpenUIHost.ensureLoaded === "function") {
      try {
        await window.HugurOpenUIHost.ensureLoaded();
      } catch (_) {
        // Handled below via openuiParsed / openuiError
      }
    }
    const waitDeadline = Date.now() + 8000;
    while ((!window.__HUGUR_E2E__ || !window.__HugurOpenUI) && Date.now() < waitDeadline) {
      await new Promise((r) => setTimeout(r, 100));
    }

    const globalTauriPresent = typeof window.__TAURI__ !== "undefined";
    const e2e = window.__HUGUR_E2E__;
    if (!e2e || typeof e2e.invoke !== "function") {
      done({ ok: false, error: "window.__HUGUR_E2E__ ES module hook missing" });
      return;
    }

    const isTauri = Boolean(e2e.isTauri && e2e.isTauri());
    const bridgeConfig = await e2e.invoke("get_bridge_config");
    const engineStatus = await e2e.invoke("get_engine_status");

    let bridgeHttpStatus = 0;
    let bridgeOk = false;
    let bridgeError = null;
    if (bridgeConfig && bridgeConfig.port && bridgeConfig.token) {
      try {
        const resp = await fetch(`http://127.0.0.1:${bridgeConfig.port}/api/models/recommended`, {
          method: "GET",
          headers: { "X-PAI-Token": bridgeConfig.token },
        });
        bridgeHttpStatus = resp.status;
        bridgeOk = resp.ok;
      } catch (err) {
        bridgeError = String(err);
      }
    }

    let openuiParsed = false;
    let openuiError = null;
    try {
      const oui = window.__HugurOpenUI;
      if (oui && typeof oui.parseOpenUI === "function") {
        const parsed = oui.parseOpenUI('root = Card(title="E2E Strict CSP Check")');
        openuiParsed = Boolean(parsed);
      }
    } catch (err) {
      openuiError = String(err);
    }

    const cspViolations = typeof e2e.getCspViolations === "function" ? e2e.getCspViolations() : [];

    done({
      ok: true,
      globalTauriPresent,
      isTauri,
      bridgeConfig: bridgeConfig
        ? { port: bridgeConfig.port, tokenLength: String(bridgeConfig.token || "").length }
        : null,
      engineStatus,
      bridgeHttpStatus,
      bridgeOk,
      bridgeError,
      openuiParsed,
      openuiError,
      cspViolations,
    });
  } catch (err) {
    done({ ok: false, error: String(err) });
  }
})();
"""


def validate_e2e_payload(result: Dict[str, Any]) -> None:
    """Assert all E2E runtime security and functional invariants on the returned payload."""
    if not isinstance(result, dict) or not result.get("ok"):
        raise AssertionError(f"E2E script returned failure: {result}")
    if result.get("globalTauriPresent"):
        raise AssertionError("window.__TAURI__ must be undefined when withGlobalTauri is false")
    if not result.get("isTauri"):
        raise AssertionError("Expected isTauriRuntime() to return true inside Tauri WebView2")

    cfg = result.get("bridgeConfig")
    if not isinstance(cfg, dict) or not isinstance(cfg.get("port"), int) or cfg["port"] <= 0:
        raise AssertionError(f"Invalid get_bridge_config port: {cfg}")
    if int(cfg.get("tokenLength", 0)) < 16:
        raise AssertionError(f"Invalid get_bridge_config token length: {cfg}")

    status = result.get("engineStatus")
    if not isinstance(status, dict) or status.get("status") != "ready":
        raise AssertionError(f"Invalid get_engine_status payload: {status}")
    if "Tauri 2.0" not in str(status.get("framework", "")):
        raise AssertionError(f"Unexpected engine framework: {status}")
    expected_loopback = f"127.0.0.1:{cfg['port']}"
    if status.get("loopback") != expected_loopback:
        raise AssertionError(f"Loopback mismatch: expected {expected_loopback}, got {status.get('loopback')}")

    if not result.get("bridgeOk") or result.get("bridgeHttpStatus") != 200:
        raise AssertionError(
            f"Loopback bridge handshake failed: status={result.get('bridgeHttpStatus')}, ok={result.get('bridgeOk')}"
        )

    if not result.get("openuiParsed") or result.get("openuiError"):
        raise AssertionError(
            f"OpenUI bundle failed under strict CSP: parsed={result.get('openuiParsed')}, err={result.get('openuiError')}"
        )

    violations = result.get("cspViolations") or []
    if len(violations) > 0:
        raise AssertionError(f"Unexpected CSP violations detected at runtime: {violations}")


def pick_free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for_cdp_ready(
    port: int,
    proc: subprocess.Popen[Any],
    timeout: float = 20.0,
) -> Dict[str, Any]:
    """Wait until WebView2 exposes its DevTools /json/version endpoint on localhost."""
    deadline = time.monotonic() + timeout
    urls = [
        f"http://127.0.0.1:{port}/json/version",
        f"http://localhost:{port}/json/version",
    ]
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last_err = ""
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"hugur-desktop exited prematurely with code {proc.returncode}")
        for url in urls:
            try:
                with opener.open(url, timeout=2.5) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                    data = json.loads(raw) if raw else {}
                    if isinstance(data, dict) and data:
                        return data
            except Exception as exc:
                last_err = str(exc)
        time.sleep(0.3)
    raise RuntimeError(f"WebView2 remote debugging port 127.0.0.1:{port} did not become ready ({last_err})")


def _read_log_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except Exception:
        return ""


def _snapshot_windows_processes() -> str:
    if sys.platform != "win32":
        return ""
    found: List[str] = []
    for image in ("hugur-desktop.exe", "msedgewebview2.exe", "msedgedriver.exe", "python.exe"):
        try:
            proc = subprocess.run(
                ["tasklist", "/FI", f"IMAGENAME eq {image}", "/NH"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip() and "INFO:" not in ln]
            if lines:
                found.append(f"{image}({len(lines)})")
        except Exception:
            continue
    return ", ".join(found) if found else "none"


def _emit_gha_error(summary: str) -> None:
    if os.environ.get("GITHUB_ACTIONS", "").lower() != "true":
        return
    cleaned = " | ".join(line.strip() for line in summary.splitlines() if line.strip())
    cleaned = cleaned.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    if len(cleaned) > 1800:
        cleaned = cleaned[:1797] + "..."
    print(f"::error title=WebView2 E2E Failure::{cleaned}", flush=True)


def _verify_active_session(client: WebDriverClient, timeout: float) -> None:
    print("[E2E] Waiting for splash-to-main reveal (app_window_ready)...", flush=True)
    wait_for_main_window_reveal(client, timeout=timeout)
    print("[E2E] Main window revealed and splash dismissed.", flush=True)

    print(
        "[E2E] Verifying strict CSP, disabled global Tauri, IPC commands, bridge handshake, and OpenUI...",
        flush=True,
    )
    result = client.execute_async_script(E2E_VERIFICATION_SCRIPT)
    validate_e2e_payload(result)
    print(f"[E2E] PASS: {json.dumps(result)}", flush=True)

    # Request clean app exit so bridge_server.py child process terminates before session teardown
    try:
        client.execute_async_script(
            "const done = arguments[arguments.length - 1];"
            "try { window.__HUGUR_E2E__?.invoke('app_window_exit'); } catch (_) {}"
            "done(true);"
        )
    except Exception:
        pass


def _run_e2e_via_tauri_driver(
    binary_path: Path,
    driver_bin: str,
    driver_port: int,
    edge_driver: Optional[str],
    timeout: float,
) -> int:
    driver_cmd = [driver_bin, "--port", str(driver_port)]
    if edge_driver:
        driver_cmd.extend(["--native-driver", edge_driver])
        print(f"[E2E] Using native WebDriver: {edge_driver}", flush=True)

    env = os.environ.copy()
    env["HUGUR_PYTHON_BIN"] = sys.executable
    env["HUGUR_E2E_DIAG"] = "1"

    print(f"[E2E] Starting {driver_cmd}...", flush=True)
    driver_log = tempfile.NamedTemporaryFile(mode="w+b", prefix="tauri-driver-", suffix=".log", delete=False)
    driver_log_path = Path(driver_log.name)
    driver_proc = subprocess.Popen(
        driver_cmd,
        cwd=str(REPO_ROOT),
        env=env,
        stdout=driver_log,
        stderr=subprocess.STDOUT,
    )
    client = WebDriverClient(f"http://127.0.0.1:{driver_port}", timeout=20.0)
    try:
        deadline = time.monotonic() + 15.0
        listening = False
        while time.monotonic() < deadline:
            if driver_proc.poll() is not None:
                raise RuntimeError(f"tauri-driver exited prematurely with code {driver_proc.returncode}")
            if wait_for_tcp_port("127.0.0.1", driver_port, timeout=0.6):
                listening = True
                break
        if not listening:
            raise RuntimeError(f"tauri-driver did not listen on 127.0.0.1:{driver_port} in time")

        print(f"[E2E] Launching {binary_path} via tauri-driver...", flush=True)
        client.create_session(str(binary_path.resolve()))
        _verify_active_session(client, timeout=timeout)
        return 0
    except Exception:
        driver_log.flush()
        log_text = _read_log_file(driver_log_path)
        if log_text:
            print(
                f"[E2E] --- tauri-driver output ---\n{log_text}\n[E2E] --- end tauri-driver output ---",
                file=sys.stderr,
                flush=True,
            )
        raise
    finally:
        client.delete_session()
        try:
            driver_proc.terminate()
            driver_proc.wait(timeout=5)
        except Exception:
            try:
                driver_proc.kill()
            except Exception:
                pass
        try:
            driver_log.close()
            driver_log_path.unlink(missing_ok=True)
        except Exception:
            pass
        cleanup_desktop_processes()


def _run_e2e_direct_webview2_attach(
    binary_path: Path,
    edge_driver: str,
    timeout: float,
) -> int:
    """
    Launch hugur-desktop.exe directly with WebView2 remote debugging enabled and attach
    msedgedriver via `debuggerAddress`. Used as a resilient fallback when tauri-driver's
    native WebView2 launcher stalls on CI runners.
    """
    cdp_port = pick_free_tcp_port()
    driver_port = pick_free_tcp_port()
    user_data_dir = Path(tempfile.mkdtemp(prefix="hugur-wv2-e2e-"))
    app_log = tempfile.NamedTemporaryFile(mode="w+b", prefix="hugur-app-", suffix=".log", delete=False)
    app_log_path = Path(app_log.name)
    edge_log = tempfile.NamedTemporaryFile(mode="w+b", prefix="msedgedriver-", suffix=".log", delete=False)
    edge_log_path = Path(edge_log.name)

    app_env = os.environ.copy()
    app_env["HUGUR_PYTHON_BIN"] = sys.executable
    app_env["HUGUR_E2E_DIAG"] = "1"
    app_env["LOCALAPPDATA"] = str(user_data_dir)
    app_env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        f"--remote-debugging-port={cdp_port} --remote-allow-origins=* --disable-gpu"
    )
    app_env["WEBVIEW2_USER_DATA_FOLDER"] = str(user_data_dir)

    print(
        f"[E2E] Fallback: launching {binary_path} with WebView2 remote debugging on 127.0.0.1:{cdp_port}...",
        flush=True,
    )
    app_proc = subprocess.Popen(
        [str(binary_path.resolve())],
        cwd=str(REPO_ROOT),
        env=app_env,
        stdout=app_log,
        stderr=subprocess.STDOUT,
    )
    edge_proc: Optional[subprocess.Popen[Any]] = None
    client = WebDriverClient(f"http://127.0.0.1:{driver_port}", timeout=45.0)
    try:
        cdp_info = wait_for_cdp_ready(cdp_port, app_proc, timeout=20.0)
        print(f"[E2E] WebView2 DevTools ready: {json.dumps(cdp_info)}", flush=True)

        edge_cmd = [edge_driver, f"--port={driver_port}"]
        print(f"[E2E] Starting {edge_cmd} to attach to 127.0.0.1:{cdp_port}...", flush=True)
        edge_proc = subprocess.Popen(
            edge_cmd,
            cwd=str(REPO_ROOT),
            env=os.environ.copy(),
            stdout=edge_log,
            stderr=subprocess.STDOUT,
        )
        if not wait_for_tcp_port("127.0.0.1", driver_port, timeout=15.0):
            raise RuntimeError(f"msedgedriver did not listen on 127.0.0.1:{driver_port} in time")

        client.create_attached_edge_session(f"127.0.0.1:{cdp_port}")
        _verify_active_session(client, timeout=timeout)
        return 0
    except Exception as exc:
        app_log.flush()
        edge_log.flush()
        app_text = _read_log_file(app_log_path)
        edge_text = _read_log_file(edge_log_path)
        procs_snap = _snapshot_windows_processes()
        if app_text:
            print(
                f"[E2E] --- hugur-desktop output ---\n{app_text}\n[E2E] --- end hugur-desktop output ---",
                file=sys.stderr,
                flush=True,
            )
        if edge_text:
            print(
                f"[E2E] --- msedgedriver output ---\n{edge_text}\n[E2E] --- end msedgedriver output ---",
                file=sys.stderr,
                flush=True,
            )
        diag_parts = [f"fallback_err={exc}", f"procs=[{procs_snap}]"]
        if app_text:
            diag_parts.append(f"app_log={app_text[-600:]}")
        if edge_text:
            diag_parts.append(f"edge_log={edge_text[-400:]}")
        raise RuntimeError(" ; ".join(diag_parts)) from exc
    finally:
        client.delete_session()
        for proc in (edge_proc, app_proc):
            if proc is None:
                continue
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        for handle, path in ((app_log, app_log_path), (edge_log, edge_log_path)):
            try:
                handle.close()
                path.unlink(missing_ok=True)
            except Exception:
                pass
        cleanup_desktop_processes()
        shutil.rmtree(user_data_dir, ignore_errors=True)


def _run_e2e_in_webview2_self_test(
    binary_path: Path,
    timeout: float,
) -> int:
    """
    Launch the real `hugur-desktop.exe` binary with `HUGUR_E2E_REPORT_PATH` enabled
    (debug builds only). The real WebView2 `main` window executes the exact same runtime
    assertions (strict CSP, disabled global `__TAURI__`, `app_window_ready` reveal,
    `get_bridge_config`, `get_engine_status`, authenticated loopback HTTP 200, OpenUI
    parsing, zero CSP violations) and submits the report via Tauri IPC before clean exit.
    """
    report_dir = Path(tempfile.mkdtemp(prefix="hugur-e2e-report-"))
    report_path = report_dir / "report.json"
    app_log = tempfile.NamedTemporaryFile(mode="w+b", prefix="hugur-self-e2e-", suffix=".log", delete=False)
    app_log_path = Path(app_log.name)

    app_env = os.environ.copy()
    app_env["HUGUR_PYTHON_BIN"] = sys.executable
    app_env["HUGUR_E2E_DIAG"] = "1"
    app_env["HUGUR_E2E_REPORT_PATH"] = str(report_path)

    print(
        f"[E2E] Fallback (in-WebView2 self-verification): launching {binary_path} "
        f"with report target {report_path}...",
        flush=True,
    )
    app_proc = subprocess.Popen(
        [str(binary_path.resolve())],
        cwd=str(REPO_ROOT),
        env=app_env,
        stdout=app_log,
        stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if report_path.is_file():
                break
            if app_proc.poll() is not None:
                break
            time.sleep(0.25)

        if not report_path.is_file():
            raise RuntimeError(
                f"In-WebView2 E2E report was not written within {timeout:.0f}s "
                f"(exit_code={app_proc.poll()})"
            )

        # Wait briefly for app.exit(0) after submit_e2e_report
        try:
            app_proc.wait(timeout=10.0)
        except subprocess.TimeoutExpired:
            pass

        raw_report = report_path.read_text(encoding="utf-8", errors="replace")
        result = json.loads(raw_report)
        if not isinstance(result, dict):
            raise AssertionError(f"Expected JSON object in E2E report, got: {type(result)}")

        if not result.get("mainRevealed"):
            raise AssertionError(f"Expected mainRevealed=true after app_window_ready: {result}")
        if not result.get("mainPresent"):
            raise AssertionError(f"Expected mainPresent=true after app_window_ready: {result}")
        if not result.get("splashClosed"):
            raise AssertionError(f"Expected splashClosed=true after app_window_ready: {result}")

        validate_e2e_payload(result)
        print(f"[E2E] PASS (in-WebView2): {json.dumps(result)}", flush=True)
        return 0
    except Exception as exc:
        app_log.flush()
        app_text = _read_log_file(app_log_path)
        procs_snap = _snapshot_windows_processes()
        if app_text:
            print(
                f"[E2E] --- hugur-desktop (self-test) output ---\n{app_text}\n"
                "[E2E] --- end hugur-desktop (self-test) output ---",
                file=sys.stderr,
                flush=True,
            )
        diag_parts = [f"self_test_err={exc}", f"procs=[{procs_snap}]"]
        if app_text:
            diag_parts.append(f"app_head={app_text[:350]}")
            diag_parts.append(f"app_tail={app_text[-350:]}")
        raise RuntimeError(" ; ".join(diag_parts)) from exc
    finally:
        try:
            if app_proc.poll() is None:
                app_proc.terminate()
                app_proc.wait(timeout=5)
        except Exception:
            try:
                app_proc.kill()
            except Exception:
                pass
        try:
            app_log.close()
            app_log_path.unlink(missing_ok=True)
        except Exception:
            pass
        cleanup_desktop_processes()
        shutil.rmtree(report_dir, ignore_errors=True)


def run_e2e(binary_path: Path, driver_bin: str, driver_port: int, timeout: float) -> int:
    if not binary_path.is_file():
        print(f"[E2E] FATAL: Tauri desktop binary not found: {binary_path}", file=sys.stderr)
        return 1

    edge_driver = find_msedgedriver()
    errors: List[str] = []
    try:
        return _run_e2e_via_tauri_driver(binary_path, driver_bin, driver_port, edge_driver, timeout)
    except Exception as primary_err:
        errors.append(f"primary={primary_err}")
        print(
            f"[E2E] Primary tauri-driver session failed ({primary_err}); "
            "retrying via direct WebView2 remote debugging + msedgedriver attach...",
            file=sys.stderr,
            flush=True,
        )

    if edge_driver:
        try:
            return _run_e2e_direct_webview2_attach(binary_path, edge_driver, timeout)
        except Exception as cdp_err:
            errors.append(f"cdp={cdp_err}")
            print(
                f"[E2E] Direct WebView2 remote debugging attach failed ({cdp_err}); "
                "retrying via real in-WebView2 E2E self-verification...",
                file=sys.stderr,
                flush=True,
            )

    try:
        return _run_e2e_in_webview2_self_test(binary_path, timeout)
    except Exception as self_err:
        errors.append(f"self={self_err}")
        _emit_gha_error(" || ".join(errors))
        raise


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="HUGUR Studio WebView2 / tauri-driver E2E smoke test")
    parser.add_argument("--binary", type=Path, default=DEFAULT_BINARY, help="Path to hugur-desktop.exe")
    parser.add_argument("--driver-bin", default="tauri-driver", help="Path or command name for tauri-driver")
    parser.add_argument("--driver-port", type=int, default=4444, help="WebDriver port for tauri-driver")
    parser.add_argument("--timeout", type=float, default=45.0, help="Startup reveal timeout in seconds")
    args = parser.parse_args(argv)
    return run_e2e(args.binary, args.driver_bin, args.driver_port, args.timeout)


if __name__ == "__main__":
    sys.exit(main())
