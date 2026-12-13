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
    for image in ("hugur-desktop.exe", "tauri-driver.exe"):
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
    // Wait briefly for ES module hooks and OpenUI bundle to finish initializing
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


def run_e2e(binary_path: Path, driver_bin: str, driver_port: int, timeout: float) -> int:
    if not binary_path.is_file():
        print(f"[E2E] FATAL: Tauri desktop binary not found: {binary_path}", file=sys.stderr)
        return 1

    driver_cmd = [driver_bin, "--port", str(driver_port)]
    edge_driver = find_msedgedriver()
    if edge_driver:
        driver_cmd.extend(["--native-driver", edge_driver])
        print(f"[E2E] Using native WebDriver: {edge_driver}", flush=True)

    env = os.environ.copy()
    env["HUGUR_PYTHON_BIN"] = sys.executable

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
    client = WebDriverClient(f"http://127.0.0.1:{driver_port}", timeout=60.0)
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
        return 0
    except Exception:
        try:
            driver_log.flush()
            log_text = driver_log_path.read_text(encoding="utf-8", errors="replace").strip()
            if log_text:
                print(f"[E2E] --- tauri-driver output ---\n{log_text}\n[E2E] --- end tauri-driver output ---", file=sys.stderr, flush=True)
        except Exception:
            pass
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
