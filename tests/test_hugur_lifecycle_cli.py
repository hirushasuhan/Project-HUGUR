"""Unit, integration, and negative-control tests for bridge-backed `hugur` lifecycle CLI & packaging."""

from __future__ import annotations

import io
import json
import os
import socket
import stat
import tempfile
import threading
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import parse_qs, urlparse

from desktop.bridge.server import (
    _remove_bridge_runtime_file,
    _write_bridge_runtime_file,
)
from research import cli_server, hugur


class _MockBridgeState:
    """In-memory state backing the loopback mock Desktop Bridge HTTP server."""

    def __init__(self, expected_token: str) -> None:
        self.expected_token = expected_token
        self.requests: list[tuple[str, str, dict[str, Any]]] = []
        self.server_running = False
        self.server_port = 1234
        self.cors_enabled = False
        self.require_auth = True
        self.raw_api_key = "hugur-" + "secret-bearer-key-do-not-print"
        self.masked_api_key = "hugur-...rint"
        self.port_conflict_ports: set[int] = {9999}
        self.active_model = "qwen2.5-coder:7b"
        self.loaded_models: list[str] = []
        self.load_configs: dict[str, dict[str, Any]] = {}
        self.logs: list[dict[str, Any]] = [
            {
                "id": 1,
                "timestamp": "2026-12-29T10:00:00Z",
                "status": 200,
                "method": "POST",
                "path": "/v1/chat/completions",
                "latency_ms": 42,
                "model": "qwen2.5-coder:7b",
            },
            {
                "id": 2,
                "timestamp": "2026-12-29T10:00:02Z",
                "status": 500,
                "method": "POST",
                "path": "/v1/chat/completions",
                "latency_ms": 15,
                "model": "qwen2.5-coder:7b",
            },
        ]
        self.log_poll_count = 0


def _make_mock_handler(state: _MockBridgeState):
    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self) -> bool:
            tok = (
                self.headers.get("X-PAI-Token")
                or self.headers.get("X-HUGUR-Token")
                or ""
            )
            if tok != state.expected_token:
                self._send_json(
                    {
                        "success": False,
                        "error": "Forbidden: missing or invalid X-PAI-Token",
                    },
                    status=403,
                )
                return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_auth():
                return
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            state.requests.append(
                ("GET", parsed.path, {k: v[0] for k, v in qs.items()})
            )

            if parsed.path == "/api/local-server/status":
                self._send_json(
                    {
                        "success": True,
                        "running": state.server_running,
                        "host": "127.0.0.1",
                        "port": state.server_port,
                        "configured_port": state.server_port,
                        "base_url": f"http://127.0.0.1:{state.server_port}/v1",
                        "require_auth": state.require_auth,
                        "api_key": state.raw_api_key,
                        "api_key_masked": state.masked_api_key,
                        "cors_enabled": state.cors_enabled,
                        "auto_start": False,
                        "last_error": "",
                        "suggested_port": None,
                        "log_count": len(state.logs),
                    }
                )
                return

            if parsed.path == "/api/local-server/logs":
                state.log_poll_count += 1
                status_filter = (qs.get("status", ["all"])[0] or "all").lower()
                after_id_raw = qs.get("after_id", [None])[0]
                after_id = int(after_id_raw) if after_id_raw is not None else None
                # Append a new error event on second poll to verify incremental cursor
                if state.log_poll_count == 2 and len(state.logs) == 2:
                    state.logs.append(
                        {
                            "id": 3,
                            "timestamp": "2026-12-29T10:00:05Z",
                            "status": 429,
                            "method": "POST",
                            "path": "/v1/completions",
                            "latency_ms": 8,
                            "model": "qwen2.5-coder:7b",
                        }
                    )
                latest_id = state.logs[-1]["id"] if state.logs else 0
                filtered = []
                for entry in reversed(state.logs):
                    if after_id is not None and entry["id"] <= after_id:
                        break
                    if status_filter == "2xx" and not (200 <= entry["status"] < 300):
                        continue
                    if status_filter == "err" and entry["status"] < 400:
                        continue
                    filtered.append(entry)
                self._send_json(
                    {
                        "success": True,
                        "total": len(state.logs),
                        "count": len(filtered),
                        "latest_id": latest_id,
                        "reset": False,
                        "logs": filtered,
                    }
                )
                return

            if parsed.path == "/api/models":
                self._send_json(
                    {
                        "ollama_online": True,
                        "active_model": state.active_model,
                        "local_models": [
                            {
                                "name": "qwen2.5-coder:7b",
                                "runtime": "ollama",
                                "size_human": "4.7 GB",
                                "supports_vision": False,
                            },
                            {
                                "name": "llava:7b",
                                "runtime": "ollama",
                                "size_human": "4.5 GB",
                                "supports_vision": True,
                            },
                        ],
                        "cloud_models": [],
                    }
                )
                return

            if parsed.path == "/api/system/memory_status":
                self._send_json(
                    {
                        "success": True,
                        "ollama_loaded_models": list(state.loaded_models),
                        "llama_running": False,
                        "sd_running": False,
                        "loading_model": None,
                        "avail_ram_mb": 12288.0,
                        "vram_used_mb": 4200.0,
                        "vram_total_mb": 8192.0,
                        "active_engines": ["ollama"] if state.loaded_models else [],
                    }
                )
                return

            if parsed.path == "/api/models/preflight_fit":
                model = qs.get("model", [""])[0]
                self._send_json(
                    {
                        "success": True,
                        "model": model,
                        "can_run": True,
                        "disk_ok": True,
                        "advisory": "Fits comfortably in VRAM.",
                    }
                )
                return

            if parsed.path == "/api/models/load_config":
                model = qs.get("model", [""])[0]
                ctx_size = int(qs.get("ctx_size", ["4096"])[0])
                ngl = int(qs.get("n_gpu_layers", ["32"])[0])
                self._send_json(
                    {
                        "success": True,
                        "model": model,
                        "effective": {
                            "ctx_size": ctx_size,
                            "native_ctx": 32768,
                            "n_gpu_layers": ngl,
                            "total_layers": 32,
                        },
                        "fit": {
                            "estimated_vram_gb": 5.2,
                            "estimated_ram_gb": 1.4,
                        },
                    }
                )
                return

            self._send_json(
                {"success": False, "error": f"Unknown GET {parsed.path}"}, status=404
            )

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_auth():
                return
            parsed = urlparse(self.path)
            length = int(self.headers.get("Content-Length") or "0")
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            state.requests.append(("POST", parsed.path, body))

            if parsed.path == "/api/local-server/config":
                if "port" in body:
                    state.server_port = int(body["port"])
                if "cors_enabled" in body:
                    state.cors_enabled = bool(body["cors_enabled"])
                if "require_auth" in body:
                    state.require_auth = bool(body["require_auth"])
                self._send_json(
                    {
                        "success": True,
                        "running": state.server_running,
                        "port": state.server_port,
                        "base_url": f"http://127.0.0.1:{state.server_port}/v1",
                        "cors_enabled": state.cors_enabled,
                        "require_auth": state.require_auth,
                        "api_key": state.raw_api_key,
                        "api_key_masked": state.masked_api_key,
                    }
                )
                return

            if parsed.path == "/api/local-server/start":
                target_port = int(body.get("port") or state.server_port)
                if target_port in state.port_conflict_ports:
                    self._send_json(
                        {
                            "success": False,
                            "running": False,
                            "port_conflict": True,
                            "suggested_port": target_port + 1,
                            "error": f"Port {target_port} is already in use on 127.0.0.1.",
                        },
                        status=409,
                    )
                    return
                state.server_port = target_port
                state.server_running = True
                self._send_json(
                    {
                        "success": True,
                        "running": True,
                        "port": state.server_port,
                        "base_url": f"http://127.0.0.1:{state.server_port}/v1",
                        "cors_enabled": state.cors_enabled,
                        "require_auth": state.require_auth,
                        "api_key": state.raw_api_key,
                        "api_key_masked": state.masked_api_key,
                    }
                )
                return

            if parsed.path == "/api/local-server/stop":
                state.server_running = False
                self._send_json(
                    {"success": True, "running": False, "port": state.server_port}
                )
                return

            if parsed.path == "/api/models/load_config":
                model = str(body.get("model") or "")
                state.load_configs[model] = dict(body.get("config") or {})
                self._send_json(
                    {
                        "success": True,
                        "model": model,
                        "saved_override": state.load_configs[model],
                    }
                )
                return

            if parsed.path == "/api/models/switch":
                model = str(body.get("model") or "")
                state.active_model = model
                if body.get("preload") and model not in state.loaded_models:
                    state.loaded_models.append(model)
                self._send_json(
                    {
                        "success": True,
                        "active_model": model,
                        "preloading": bool(body.get("preload")),
                        "loading_model": model if body.get("preload") else None,
                    }
                )
                return

            if parsed.path == "/api/models/eject":
                if body.get("eject_all"):
                    evicted = list(state.loaded_models)
                    state.loaded_models.clear()
                else:
                    target = str(body.get("model") or "")
                    evicted = [target] if target in state.loaded_models else []
                    state.loaded_models = [
                        m for m in state.loaded_models if m != target
                    ]
                self._send_json(
                    {
                        "success": True,
                        "evicted": evicted,
                        "evicted_count": len(evicted),
                        "nothing_evicted": len(evicted) == 0,
                    }
                )
                return

            if parsed.path == "/api/models/pull":
                model = str(body.get("model") or "")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                if model == "broken-model":
                    events = [
                        {"status": "downloading", "percent": 10},
                        {"status": "error", "error": "Model manifest not found"},
                    ]
                else:
                    events = [
                        {"status": "downloading", "completed": 50, "total": 100},
                        {"status": "success", "message": f"Pulled {model}"},
                    ]
                for ev in events:
                    self.wfile.write(f"data: {json.dumps(ev)}\n\n".encode())
                self.wfile.flush()
                return

            self._send_json(
                {"success": False, "error": f"Unknown POST {parsed.path}"}, status=404
            )

    return _Handler


def _get_unused_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class TestPackagingAndBridgeDiscovery(unittest.TestCase):
    def test_pyproject_declares_hugur_console_script(self) -> None:
        pyproject_path = Path(__file__).resolve().parent.parent / "pyproject.toml"
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        scripts = data.get("project", {}).get("scripts", {})
        self.assertEqual(scripts.get("hugur"), "research.hugur:main")

    def test_bridge_runtime_file_write_permissions_and_cleanup(self) -> None:
        token_val = "tok-" + "runtime-discovery-test-secret"
        with tempfile.TemporaryDirectory() as tmpdir:
            runtime_path = Path(tmpdir) / ".pai" / "bridge_runtime.json"
            written = _write_bridge_runtime_file(
                actual_port=18765,
                host="127.0.0.1",
                token=token_val,
                pid=424242,
                runtime_path=runtime_path,
            )
            self.assertEqual(written, runtime_path)
            self.assertTrue(runtime_path.is_file())
            if os.name != "nt":
                mode = stat.S_IMODE(runtime_path.stat().st_mode)
                self.assertEqual(mode, 0o600)

            parsed = json.loads(runtime_path.read_text(encoding="utf-8"))
            self.assertEqual(parsed["host"], "127.0.0.1")
            self.assertEqual(parsed["port"], 18765)
            self.assertEqual(parsed["pid"], 424242)
            self.assertEqual(parsed["token"], token_val)

            # Negative control: mismatched PID must NOT remove another instance's discovery file
            self.assertFalse(
                _remove_bridge_runtime_file(
                    expected_pid=999999, runtime_path=runtime_path
                )
            )
            self.assertTrue(runtime_path.is_file())

            # Matching PID cleanly removes discovery file
            self.assertTrue(
                _remove_bridge_runtime_file(
                    expected_pid=424242, runtime_path=runtime_path
                )
            )
            self.assertFalse(runtime_path.exists())

    def test_discover_bridge_config_env_override_and_validation(self) -> None:
        file_tok = "tok-" + "from-runtime-file"
        env_tok = "tok-" + "from-env-override"
        with tempfile.TemporaryDirectory() as tmpdir:
            runtime_path = Path(tmpdir) / "bridge_runtime.json"
            runtime_path.write_text(
                json.dumps(
                    {"host": "127.0.0.1", "port": 9123, "pid": 123, "token": file_tok}
                ),
                encoding="utf-8",
            )

            # Runtime file discovery
            cfg_file = cli_server.discover_bridge_config(
                env={}, runtime_path=runtime_path
            )
            self.assertEqual(cfg_file.port, 9123)
            self.assertEqual(cfg_file.token, file_tok)
            self.assertEqual(cfg_file.source, "runtime_file")

            # Explicit env override wins
            cfg_env = cli_server.discover_bridge_config(
                env={"HUGUR_BRIDGE_PORT": "9456", "HUGUR_BRIDGE_TOKEN": env_tok},
                runtime_path=runtime_path,
            )
            self.assertEqual(cfg_env.port, 9456)
            self.assertEqual(cfg_env.token, env_tok)
            self.assertEqual(cfg_env.source, "env")

            # Negative control: invalid port raises BridgeConfigError
            with self.assertRaises(cli_server.BridgeConfigError):
                cli_server.discover_bridge_config(
                    env={"HUGUR_BRIDGE_PORT": "not-a-port"}, runtime_path=runtime_path
                )
            with self.assertRaises(cli_server.BridgeConfigError):
                cli_server.discover_bridge_config(
                    env={"HUGUR_BRIDGE_PORT": "70000"}, runtime_path=runtime_path
                )

    def test_bridge_client_rejects_non_loopback_host(self) -> None:
        bad_cfg = cli_server.BridgeConfig(
            port=8765, token="t", source="env", host="0.0.0.0"
        )
        with self.assertRaises(cli_server.BridgeConfigError):
            cli_server.BridgeClient(bad_cfg)


class TestHugurLifecycleCLI(unittest.TestCase):
    def setUp(self) -> None:
        self.token = "tok-" + "mock-bridge-session-auth"
        self.state = _MockBridgeState(expected_token=self.token)
        self.httpd = ThreadingHTTPServer(
            ("127.0.0.1", 0), _make_mock_handler(self.state)
        )
        self.port = int(self.httpd.server_address[1])
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "HUGUR_BRIDGE_PORT": str(self.port),
                "HUGUR_BRIDGE_TOKEN": self.token,
            },
            clear=False,
        )
        self.env_patch.start()

    def tearDown(self) -> None:
        self.env_patch.stop()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2.0)

    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            rc = hugur.main(argv)
        return rc, out_buf.getvalue(), err_buf.getvalue()

    def test_server_start_status_stop_and_secret_redaction(self) -> None:
        rc, out, err = self._run_cli(
            ["server", "start", "--port", "1234", "--cors", "--no-auth", "--json"]
        )
        self.assertEqual(rc, 0, msg=err)
        data = json.loads(out)
        self.assertTrue(data["running"])
        self.assertEqual(data["port"], 1234)
        self.assertTrue(data["cors_enabled"])
        self.assertFalse(data["require_auth"])
        # Negative control: raw Bearer API key & bridge token must never be printed
        self.assertNotIn("api_key", data)
        self.assertNotIn(self.state.raw_api_key, out + err)
        self.assertNotIn(self.token, out + err)
        self.assertEqual(data["api_key_masked"], self.state.masked_api_key)

        rc_st, out_st, err_st = self._run_cli(["server", "status", "--json"])
        self.assertEqual(rc_st, 0, msg=err_st)
        st_data = json.loads(out_st)
        self.assertTrue(st_data["running"])
        self.assertNotIn("api_key", st_data)
        self.assertNotIn(self.state.raw_api_key, out_st + err_st)

        rc_stop, out_stop, err_stop = self._run_cli(["server", "stop"])
        self.assertEqual(rc_stop, 0, msg=err_stop)
        self.assertIn("stopped", out_stop.lower())
        self.assertFalse(self.state.server_running)

    def test_server_start_port_conflict_returns_nonzero(self) -> None:
        rc, _out, err = self._run_cli(["server", "start", "--port", "9999"])
        self.assertEqual(rc, 1)
        self.assertIn("already in use", err)
        self.assertIn("--port 10000", err)

    def test_load_estimate_only_does_not_load_model(self) -> None:
        rc, out, err = self._run_cli(
            [
                "load",
                "qwen2.5-coder:7b",
                "--context-length",
                "8192",
                "--gpu",
                "0.5",
                "--estimate-only",
                "--json",
            ]
        )
        self.assertEqual(rc, 0, msg=err)
        data = json.loads(out)
        self.assertTrue(data["estimate_only"])
        self.assertEqual(data["load_config"]["effective"]["ctx_size"], 8192)
        self.assertEqual(data["load_config"]["effective"]["n_gpu_layers"], 16)
        self.assertEqual(self.state.loaded_models, [])
        posted_paths = [p for m, p, _ in self.state.requests if m == "POST"]
        self.assertNotIn("/api/models/switch", posted_paths)
        self.assertNotIn("/api/models/load_config", posted_paths)

    def test_load_ps_unload_lifecycle_and_negative_controls(self) -> None:
        # Invalid --gpu negative control
        rc_bad, _out_bad, err_bad = self._run_cli(
            ["load", "qwen2.5-coder:7b", "--gpu", "bogus"]
        )
        self.assertEqual(rc_bad, 1)
        self.assertIn("Invalid --gpu", err_bad)

        # Load with context-length and gpu=max
        rc, out, err = self._run_cli(
            [
                "load",
                "qwen2.5-coder:7b",
                "--context-length",
                "8192",
                "--gpu",
                "max",
                "--json",
            ]
        )
        self.assertEqual(rc, 0, msg=err)
        load_data = json.loads(out)
        self.assertTrue(load_data["preloading"])
        self.assertEqual(
            self.state.load_configs["qwen2.5-coder:7b"],
            {"ctx_size": 8192, "n_gpu_layers": 32},
        )

        # ps --json shows loaded model and memory telemetry
        rc_ps, out_ps, err_ps = self._run_cli(["ps", "--json"])
        self.assertEqual(rc_ps, 0, msg=err_ps)
        ps_data = json.loads(out_ps)
        self.assertEqual(len(ps_data["loaded_models"]), 1)
        self.assertEqual(ps_data["loaded_models"][0]["name"], "qwen2.5-coder:7b")
        self.assertEqual(ps_data["memory"]["vram_used_mb"], 4200.0)

        # Negative control: unload without model or --all fails
        rc_u0, _out_u0, err_u0 = self._run_cli(["unload"])
        self.assertEqual(rc_u0, 1)
        self.assertIn("--all", err_u0)

        # unload --all clears loaded models
        rc_u, out_u, err_u = self._run_cli(["unload", "--all", "--json"])
        self.assertEqual(rc_u, 0, msg=err_u)
        u_data = json.loads(out_u)
        self.assertEqual(u_data["evicted"], ["qwen2.5-coder:7b"])
        self.assertEqual(self.state.loaded_models, [])

    def test_ls_and_get_sse_streaming(self) -> None:
        rc_ls, out_ls, err_ls = self._run_cli(["ls", "--json"])
        self.assertEqual(rc_ls, 0, msg=err_ls)
        ls_data = json.loads(out_ls)
        self.assertEqual(len(ls_data["local_models"]), 2)

        # Pull success SSE
        rc_get, out_get, err_get = self._run_cli(["get", "qwen2.5-coder:7b", "--json"])
        self.assertEqual(rc_get, 0, msg=err_get)
        events = [json.loads(line) for line in out_get.strip().splitlines()]
        self.assertEqual(events[-1]["status"], "success")

        # Negative control: Pull error SSE returns exit code 1
        rc_err, _out_err, _err_err = self._run_cli(["get", "broken-model"])
        self.assertEqual(rc_err, 1)

    def test_log_stream_incremental_cursor_and_ctrl_c(self) -> None:
        # Stop after 2nd sleep via KeyboardInterrupt to verify incremental polling + clean exit 0
        sleep_calls = 0

        def _fake_sleep(_sec: float) -> None:
            nonlocal sleep_calls
            sleep_calls += 1
            if sleep_calls >= 2:
                raise KeyboardInterrupt

        with mock.patch("research.cli_server.time.sleep", side_effect=_fake_sleep):
            rc, out, err = self._run_cli(
                ["log", "stream", "--filter", "err", "--json", "--interval", "0.05"]
            )
        self.assertEqual(rc, 0, msg=err)
        lines = [json.loads(line) for line in out.strip().splitlines()]
        # Poll 1 yields id=2 (status 500), Poll 2 yields id=3 (status 429) with after_id=2
        self.assertEqual([ev["id"] for ev in lines], [2, 3])
        log_queries = [
            q
            for m, p, q in self.state.requests
            if m == "GET" and p == "/api/local-server/logs"
        ]
        self.assertGreaterEqual(len(log_queries), 2)
        self.assertNotIn("after_id", log_queries[0])
        self.assertEqual(log_queries[1].get("after_id"), "2")

    def test_unreachable_bridge_returns_actionable_error_without_hanging(self) -> None:
        closed_port = _get_unused_loopback_port()
        with mock.patch.dict(
            os.environ,
            {"HUGUR_BRIDGE_PORT": str(closed_port), "HUGUR_BRIDGE_TOKEN": self.token},
            clear=False,
        ):
            rc, out, err = self._run_cli(["server", "status"])
        self.assertEqual(rc, 1)
        self.assertIn("unreachable", err.lower())
        self.assertIn("--start-bridge", err)
        self.assertNotIn(self.token, out + err)

    def test_start_bridge_flag_launches_headless_when_unreachable(self) -> None:
        closed_port = _get_unused_loopback_port()
        live_cfg = cli_server.BridgeConfig(
            port=self.port, token=self.token, source="runtime_file", pid=os.getpid()
        )
        with (
            mock.patch.dict(
                os.environ,
                {
                    "HUGUR_BRIDGE_PORT": str(closed_port),
                    "HUGUR_BRIDGE_TOKEN": self.token,
                },
                clear=False,
            ),
            mock.patch(
                "research.cli_server.start_local_bridge_headless",
                return_value=live_cfg,
            ) as mock_launch,
        ):
            rc, out, err = self._run_cli(
                ["server", "status", "--json", "--start-bridge"]
            )
        self.assertEqual(rc, 0, msg=err)
        mock_launch.assert_called_once()
        self.assertFalse(json.loads(out)["running"])


if __name__ == "__main__":
    unittest.main()
