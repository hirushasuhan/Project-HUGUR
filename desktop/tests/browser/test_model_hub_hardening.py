"""
Automated browser E2E and negative-control tests for Model Hub hardening,
offline recovery, and q4_0 KV profile labels in HUGUR Desktop UI.

Verifies:
1. Discover offline recovery card renders plain-language guidance with working
   Retry and Open Local Libraries buttons on HTTP errors, non-JSON HTML, or
   network failures (zero raw SyntaxError / Unexpected token / DOCTYPE text).
2. Download Queue .btn-q-action controls disable card buttons while in flight
   and show clear error toasts on HTTP 500 or { success: false }.
3. Local Libraries .hub-local-runtime-sel disables while pending, reverts to
   its prior value, and shows an error toast on /api/hub/watch_folders failure.
4. Indexed GGUF Use in Chat (.btn-use-indexed-model) shows zero green success
   toasts when /api/models/switch fails or offline consent cancels, and avoids
   duplicate success toasts on success.
5. Top-bar memory popover (#popover-hw-profile), Model Hub (#setting-hw-profile),
   and MCP Hardware Inspector (#hugur-mcp-hw-profile-select) all display q4_0 KV
   for max_context.
"""

import json
import os
import threading
import time
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIR = REPO_ROOT / "desktop" / "ui"
REQUIRE_BROWSER_TESTS = os.environ.get("HUGUR_REQUIRE_BROWSER_TESTS", "").strip() == "1"

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


class _ModelHubMockState:
    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        with self.lock:
            self.search_mode = "ok"  # ok | http_503_html | ok_200_html | api_error
            self.search_delays_by_query = {}
            self.search_models_by_query = {}
            self.detail_delays_by_id = {}
            self.detail_models_by_id = {}
            self.watch_folders_get_mode = "ok"  # ok | http_500_html | api_error
            self.watch_folders_get_count = 0
            self.preflight_get_count = 0
            self.switched_models = []
            self.queue_get_mode = "ok"  # ok | http_500_html | api_error
            self.queue_get_count = 0
            self.queue_post_mode = "ok"  # ok | http_500 | api_error
            self.queue_post_delay = 0.0
            self.queue_actions = []
            self.runtime_post_mode = "ok"  # ok | http_500_html | api_error
            self.runtime_post_delay = 0.0
            self.unlink_post_mode = "ok"  # ok | http_500_html | api_error
            self.unlink_post_delay = 0.0
            self.unlink_actions = []
            self.switch_mode = "ok"  # ok | http_500 | api_error
            self.indexed_models = [
                {
                    "name": "qwen2.5-coder-7b-q4_k_m.gguf",
                    "path": "/models/qwen2.5-coder-7b-q4_k_m.gguf",
                    "size_gb": 4.7,
                    "quantization": "Q4_K_M",
                    "context_length": 32768,
                    "preferred_runtime": "llama.cpp",
                    "fit": {"fit_badge": "FITS GPU", "fit_level": "good"},
                }
            ]
            self.queue_jobs = [
                {
                    "job_id": "job-1",
                    "model_id": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF",
                    "quantization": "Q4_K_M",
                    "status": "downloading",
                    "progress_pct": 42.5,
                    "files": [
                        {
                            "filename": "qwen2.5-coder-7b-q4_k_m.gguf",
                            "downloaded_bytes": 2000000000,
                            "size_bytes": 4700000000,
                            "status": "downloading",
                            "sha256_verified": False,
                        }
                    ],
                },
                {
                    "job_id": "job-2",
                    "model_id": "meta-llama/Llama-3.2-3B-GGUF",
                    "quantization": "Q4_K_M",
                    "status": "error",
                    "progress_pct": 12.0,
                    "error": "Connection reset",
                    "files": [],
                },
            ]


class _MockModelHubHandler(SimpleHTTPRequestHandler):
    state: _ModelHubMockState = None  # type: ignore[assignment]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def log_message(self, format, *args):
        pass

    def _send_json(self, payload, status=200):
        raw = json.dumps(payload).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_html(self, html_text, status=200):
        raw = html_text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        try:
            return json.loads(raw)
        except Exception:
            return {}

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        st = self.state

        if path.startswith("/api/"):
            if path == "/api/health":
                return self._send_json({"status": "ok", "ready": True})
            if path == "/api/status":
                return self._send_json(
                    {
                        "success": True,
                        "internet_enabled": False,
                        "factcheck_enabled": False,
                        "active_model": "llama3.2:3b",
                    }
                )
            if path == "/api/system/preflight":
                with st.lock:
                    st.preflight_get_count += 1
                return self._send_json(
                    {
                        "ready": True,
                        "ollama": {"installed": True, "running": True},
                        "models": {"installed": ["llama3.2:3b"], "count": 1},
                        "cloud": {
                            "internet_enabled": False,
                            "configured_models": [],
                            "has_cloud_chat": False,
                        },
                    }
                )
            if path == "/api/hub/search":
                qs = parse_qs(parsed.query)
                query = (qs.get("q") or [""])[0]
                with st.lock:
                    mode = st.search_mode
                    delay = st.search_delays_by_query.get(query, 0.0)
                    custom_models = st.search_models_by_query.get(query)
                if delay > 0:
                    time.sleep(delay)
                if mode == "http_503_html":
                    return self._send_html(
                        "<!DOCTYPE html><html><body>503 Bridge Offline</body></html>",
                        status=503,
                    )
                if mode == "ok_200_html":
                    return self._send_html(
                        "<!DOCTYPE html><html><body>Static fallback</body></html>",
                        status=200,
                    )
                if mode == "api_error":
                    return self._send_json(
                        {"success": False, "error": "Catalog index unavailable"},
                        status=200,
                    )
                models = (
                    list(custom_models)
                    if custom_models is not None
                    else [
                        {
                            "id": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF",
                            "name": "Qwen2.5 Coder 7B",
                            "registry": "huggingface",
                            "params": "7B",
                            "downloads": 125000,
                            "capabilities": ["code"],
                            "fit": {"fit_badge": "FITS GPU", "fit_level": "good"},
                        },
                        {
                            "id": "deepseek-r1:1.5b",
                            "name": "deepseek-r1:1.5b",
                            "registry": "ollama",
                            "params": "1.5B",
                            "downloads": 2400000,
                            "capabilities": ["reasoning"],
                            "fit": {"fit_badge": "FULL GPU", "fit_level": "good"},
                        },
                    ]
                )
                return self._send_json(
                    {
                        "success": True,
                        "offline": False,
                        "models": models,
                    }
                )
            if path == "/api/hub/model_detail":
                qs = parse_qs(parsed.query)
                model_id = (qs.get("id") or [""])[0]
                registry = (qs.get("registry") or ["huggingface"])[0]
                with st.lock:
                    delay = st.detail_delays_by_id.get(model_id, 0.0)
                    custom_detail = st.detail_models_by_id.get(model_id)
                if delay > 0:
                    time.sleep(delay)
                if custom_detail is not None:
                    return self._send_json({"success": True, "model": custom_detail})
                if registry == "ollama":
                    return self._send_json(
                        {
                            "success": True,
                            "model": {
                                "id": model_id,
                                "name": model_id,
                                "registry": "ollama",
                                "arch": "qwen2",
                                "num_layers": 28,
                                "native_ctx": 32768,
                                "desc": "DeepSeek R1 distilled reasoning model",
                                "fit": {
                                    "fit_badge": "FULL GPU",
                                    "fit_level": "good",
                                    "gpu_layers": 28,
                                    "total_layers": 28,
                                    "estimated_vram_gb": 1.4,
                                },
                                "quantizations": [
                                    {
                                        "quant": "Q4_K_M",
                                        "tag": model_id,
                                        "size_gb": 1.1,
                                    }
                                ],
                                "mmproj_files": [],
                            },
                        }
                    )
                return self._send_json(
                    {
                        "success": True,
                        "model": {
                            "id": model_id,
                            "name": "Qwen2.5 Coder 7B",
                            "registry": "huggingface",
                            "arch": "qwen2",
                            "num_layers": 28,
                            "native_ctx": 32768,
                            "fit": {
                                "fit_badge": "FULL GPU",
                                "fit_level": "good",
                                "gpu_layers": 28,
                                "total_layers": 28,
                                "estimated_vram_gb": 4.9,
                            },
                            "quantizations": [
                                {
                                    "quant": "Q4_K_M",
                                    "size_gb": 4.7,
                                    "shards": [
                                        {
                                            "filename": "qwen2.5-coder-7b-q4_k_m.gguf",
                                            "url": "https://example.invalid/qwen2.5-coder-7b-q4_k_m.gguf",
                                            "size_bytes": 4700000000,
                                            "sha256": "abc123",
                                        }
                                    ],
                                }
                            ],
                            "mmproj_files": [],
                        },
                    }
                )
            if path == "/api/hub/watch_folders":
                with st.lock:
                    st.watch_folders_get_count += 1
                    mode = st.watch_folders_get_mode
                    indexed = list(st.indexed_models)
                if mode == "http_500_html":
                    return self._send_html(
                        "<!DOCTYPE html><html><body>500 Watch Folder Error</body></html>",
                        status=500,
                    )
                if mode == "api_error":
                    return self._send_json(
                        {"success": False, "error": "Watch folder index locked"},
                        status=200,
                    )
                return self._send_json(
                    {
                        "success": True,
                        "watch_folders": [
                            {"path": "/models", "model_count": len(indexed)}
                        ],
                        "detected_folders": [],
                        "models": indexed,
                    }
                )
            if path == "/api/hub/queue":
                with st.lock:
                    st.queue_get_count += 1
                    mode = st.queue_get_mode
                    jobs = list(st.queue_jobs)
                if mode == "http_500_html":
                    return self._send_html(
                        "<!DOCTYPE html><html><body>500 Queue Error</body></html>",
                        status=500,
                    )
                if mode == "api_error":
                    return self._send_json(
                        {"success": False, "error": "Queue service unavailable"},
                        status=200,
                    )
                return self._send_json({"success": True, "jobs": jobs})
            if path == "/api/models":
                return self._send_json({"models": [], "active": "llama3.2:3b"})
            if path == "/api/models/recommended":
                return self._send_json({"models": []})
            if path == "/api/hardware":
                return self._send_json({"tier": "BALANCED", "ram_gb": 16})
            if path == "/api/skills":
                return self._send_json({"skills": []})
            if path == "/api/team/roster":
                return self._send_json({"roster": []})
            if path == "/api/security/status":
                return self._send_json(
                    {"pending": [], "resolved": [], "mcp_servers": []}
                )
            return self._send_json({"success": True})

        return super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        body = self._read_json_body()
        st = self.state

        if path == "/api/hub/queue":
            with st.lock:
                delay = st.queue_post_delay
                mode = st.queue_post_mode
                st.queue_actions.append(body)
            if delay > 0:
                time.sleep(delay)
            if mode == "http_500":
                return self._send_html(
                    "<!DOCTYPE html><html><body>Internal Server Error</body></html>",
                    status=500,
                )
            if mode == "api_error":
                return self._send_json(
                    {"success": False, "error": "Queue worker busy"},
                    status=200,
                )
            return self._send_json({"success": True})

        if path == "/api/hub/watch_folders":
            action = body.get("action", "")
            with st.lock:
                if action == "remove":
                    delay = st.unlink_post_delay
                    mode = st.unlink_post_mode
                    st.unlink_actions.append(body)
                else:
                    delay = st.runtime_post_delay
                    mode = st.runtime_post_mode
            if delay > 0:
                time.sleep(delay)
            if mode == "http_500_html":
                return self._send_html(
                    "<!DOCTYPE html><html><body>500 Error</body></html>",
                    status=500,
                )
            if mode == "api_error":
                err_msg = (
                    "Failed to remove watch folder"
                    if action == "remove"
                    else "Runtime unavailable"
                )
                return self._send_json(
                    {"success": False, "error": err_msg},
                    status=200,
                )
            return self._send_json({"success": True})

        if path == "/api/models/switch":
            with st.lock:
                mode = st.switch_mode
                st.switched_models.append(body.get("model", ""))
            if mode == "http_500":
                return self._send_html(
                    "<!DOCTYPE html><html><body>Switch crashed</body></html>",
                    status=500,
                )
            if mode == "api_error":
                return self._send_json(
                    {"success": False, "error": "Model file missing"},
                    status=200,
                )
            return self._send_json(
                {
                    "success": True,
                    "active_model": body.get("model", ""),
                    "preloading": False,
                }
            )

        return self._send_json({"success": True})


@unittest.skipUnless(
    HAS_PLAYWRIGHT or REQUIRE_BROWSER_TESTS,
    "Playwright is not installed; set HUGUR_REQUIRE_BROWSER_TESTS=1 to fail instead of skipping.",
)
class TestModelHubHardening(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not HAS_PLAYWRIGHT:
            raise RuntimeError(
                "Playwright is required when HUGUR_REQUIRE_BROWSER_TESTS=1"
            )
        cls.mock_state = _ModelHubMockState()

        class _BoundHandler(_MockModelHubHandler):
            state = cls.mock_state

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _BoundHandler)
        cls.port = cls.server.server_address[1]
        cls.server_thread = threading.Thread(
            target=cls.server.serve_forever, daemon=True
        )
        cls.server_thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.port}"

        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.browser.close()
        finally:
            try:
                cls.playwright.stop()
            finally:
                cls.server.shutdown()
                cls.server.server_close()

    def setUp(self):
        self.mock_state.reset()
        self.context = self.browser.new_context(
            viewport={"width": 1366, "height": 900},
            bypass_csp=True,
        )
        self.page = self.context.new_page()

    def tearDown(self):
        self.context.close()

    def _open_model_manager(self):
        self.page.goto(
            f"{self.base_url}/index.html#token=test-token&port={self.port}",
            wait_until="load",
        )
        self.page.evaluate(
            """() => {
                for (const id of ['startup-resource-overlay', 'preflight-modal', 'onboarding-modal']) {
                    const el = document.getElementById(id);
                    if (el) el.classList.add('hidden');
                }
                document.querySelectorAll('[inert]').forEach(el => el.removeAttribute('inert'));
            }"""
        )
        self.page.wait_for_selector(
            '.nav-item[data-tab="models"]', state="visible", timeout=15000
        )
        self.page.click('.nav-item[data-tab="models"]')
        self.page.wait_for_selector("#view-models.active", timeout=10000)

    def _clear_toasts(self):
        self.page.evaluate(
            """() => {
                const c = document.getElementById('toast-container');
                if (c) c.innerHTML = '';
            }"""
        )

    def test_discover_offline_recovery_retry_and_open_local(self):
        self.mock_state.search_mode = "http_503_html"
        self._open_model_manager()
        self.page.wait_for_selector("#btn-hub-discover-retry", timeout=10000)

        empty_text = self.page.locator("#hub-model-list .hub-empty-state").inner_text()
        self.assertIn("Local bridge is unreachable", empty_text)
        self.assertNotIn("Unexpected token", empty_text)
        self.assertNotIn("<!DOCTYPE", empty_text)
        self.assertNotIn("SyntaxError", empty_text)

        # Retry succeeds once bridge recovers
        self.mock_state.search_mode = "ok"
        self.page.click("#btn-hub-discover-retry")
        self.page.wait_for_selector("#hub-model-list .hub-model-card", timeout=10000)

        # Non-JSON 200 HTML response also triggers clean offline recovery card
        self.mock_state.search_mode = "ok_200_html"
        self.page.evaluate("() => loadHubSearch({ forceRefresh: true })")
        self.page.wait_for_selector("#btn-hub-open-local", timeout=10000)
        html_fallback_text = self.page.locator(
            "#hub-model-list .hub-empty-state"
        ).inner_text()
        self.assertIn("Local bridge is unreachable", html_fallback_text)
        self.assertNotIn("Unexpected token", html_fallback_text)

        # Secondary button opens Local Libraries tab
        self.page.click("#btn-hub-open-local")
        self.page.wait_for_selector("#hub-panel-local.active", timeout=10000)

    def test_download_queue_disables_buttons_and_reports_errors(self):
        self._open_model_manager()
        self.page.click("#hub-tab-queue")
        self.page.wait_for_selector("#hub-queue-list .hub-queue-card", timeout=10000)
        self._clear_toasts()

        # HTTP 500 with delay -> buttons disable in flight, error toast shown, buttons re-enable
        self.mock_state.queue_post_mode = "http_500"
        self.mock_state.queue_post_delay = 0.25
        first_card = self.page.locator("#hub-queue-list .hub-queue-card").first
        pause_btn = first_card.locator('.btn-q-action[data-action="pause"]')
        cancel_btn = first_card.locator('.btn-q-action[data-action="cancel"]')

        pause_btn.click()
        self.assertTrue(pause_btn.is_disabled())
        self.assertTrue(cancel_btn.is_disabled())

        self.page.wait_for_selector(".toast-error", timeout=10000)
        self.page.wait_for_function(
            """() => {
                const btns = Array.from(document.querySelectorAll('#hub-queue-list .hub-queue-card:first-child .btn-q-action'));
                return btns.length > 0 && btns.every((b) => !b.disabled);
            }""",
            timeout=10000,
        )
        toast_text = self.page.locator(".toast-error").first.inner_text()
        self.assertNotIn("Unexpected token", toast_text)
        self.assertNotIn("<!DOCTYPE", toast_text)

        # { success: false } -> error toast with server error message
        self._clear_toasts()
        self.mock_state.queue_post_mode = "api_error"
        self.mock_state.queue_post_delay = 0.0
        cancel_btn.click()
        self.page.wait_for_selector(".toast-error", timeout=10000)
        self.assertIn(
            "Queue worker busy", self.page.locator(".toast-error").first.inner_text()
        )
        self.assertFalse(cancel_btn.is_disabled())

    def test_local_runtime_selector_rollback_and_error_toast(self):
        self._open_model_manager()
        self.page.click("#hub-tab-local")
        self.page.wait_for_selector(".hub-local-runtime-sel", timeout=10000)
        sel = self.page.locator(".hub-local-runtime-sel").first
        self.assertEqual(sel.input_value(), "llama.cpp")
        self._clear_toasts()

        # API { success: false } -> reverts to llama.cpp and shows error toast
        self.mock_state.runtime_post_mode = "api_error"
        self.mock_state.runtime_post_delay = 0.2
        sel.select_option("ollama")
        self.page.wait_for_selector(".toast-error", timeout=10000)
        self.assertEqual(sel.input_value(), "llama.cpp")
        self.assertFalse(sel.is_disabled())
        self.assertIn(
            "Runtime unavailable", self.page.locator(".toast-error").first.inner_text()
        )

        # HTTP 500 HTML -> reverts to llama.cpp and shows clean error toast
        self._clear_toasts()
        self.mock_state.runtime_post_mode = "http_500_html"
        self.mock_state.runtime_post_delay = 0.0
        sel.select_option("ollama")
        self.page.wait_for_selector(".toast-error", timeout=10000)
        self.assertEqual(sel.input_value(), "llama.cpp")
        self.assertNotIn(
            "Unexpected token", self.page.locator(".toast-error").first.inner_text()
        )

        # Success -> keeps ollama and shows success toast
        self._clear_toasts()
        self.mock_state.runtime_post_mode = "ok"
        sel.select_option("ollama")
        self.page.wait_for_selector(".toast-success", timeout=10000)
        self.assertEqual(sel.input_value(), "ollama")

    def test_use_in_chat_no_false_or_duplicate_success_toasts(self):
        self._open_model_manager()
        self.page.click("#hub-tab-local")
        self.page.wait_for_selector(".btn-use-indexed-model", timeout=10000)
        use_btn = self.page.locator(".btn-use-indexed-model").first

        # HTTP 500 -> zero green toasts, error toast displayed
        self._clear_toasts()
        self.mock_state.switch_mode = "http_500"
        use_btn.click()
        self.page.wait_for_selector(".toast-error", timeout=10000)
        self.assertEqual(self.page.locator(".toast-success").count(), 0)

        # { success: false } -> zero green toasts, error toast displayed
        self._clear_toasts()
        self.mock_state.switch_mode = "api_error"
        use_btn.click()
        self.page.wait_for_selector(".toast-error", timeout=10000)
        self.assertEqual(self.page.locator(".toast-success").count(), 0)

        # Offline consent pause -> returns { ok: false, reason: 'consent_required' }, zero green toasts
        self._clear_toasts()
        consent_result = self.page.evaluate(
            """() => {
                window.__configuredCloudModels = [{ model_name: 'openai:gpt-4o' }];
                return switchModel('openai:gpt-4o');
            }"""
        )
        self.assertFalse(consent_result.get("ok"))
        self.assertEqual(consent_result.get("reason"), "consent_required")
        self.assertEqual(self.page.locator(".toast-success").count(), 0)
        self.page.evaluate(
            """() => {
                window.__configuredCloudModels = [];
                const m = document.getElementById('online-consent-modal');
                if (m) m.classList.add('hidden');
            }"""
        )

        # Success -> exactly 1 green toast (no duplicate)
        self._clear_toasts()
        self.mock_state.switch_mode = "ok"
        use_btn.click()
        self.page.wait_for_selector(".toast-success", timeout=10000)
        self.page.wait_for_timeout(150)
        self.assertEqual(self.page.locator(".toast-success").count(), 1)

    def test_kv_profile_selectors_display_q4_0_kv(self):
        self._open_model_manager()

        popover_label = self.page.locator(
            '#popover-hw-profile option[value="max_context"]'
        ).inner_text()
        hub_label = self.page.locator(
            '#setting-hw-profile option[value="max_context"]'
        ).inner_text()
        self.assertEqual(popover_label.strip(), "Max Context Window (q4_0 KV)")
        self.assertEqual(hub_label.strip(), "Max Context Window (q4_0 KV)")

        # Mount MCP Hardware Inspector and verify #hugur-mcp-hw-profile-select in DOM
        mcp_label = self.page.evaluate(
            """() => {
                const host = document.createElement('div');
                host.id = 'test-mcp-hw-host';
                document.body.appendChild(host);
                window.HugurMcpAppHost._renderBuiltinPane(
                    host,
                    'ui://hugur/hardware-resource-inspector',
                    {}
                );
                const opt = host.querySelector('#hugur-mcp-hw-profile-select option[value="max_context"]');
                return opt ? opt.textContent.trim() : null;
            }"""
        )
        self.assertEqual(mcp_label, "Max Context (q4_0 KV)")
        self.assertNotIn("q8_0 KV", popover_label)
        self.assertNotIn("q8_0 KV", hub_label)
        self.assertNotIn("q8_0 KV", mcp_label)

    def test_inspector_locks_ollama_runtime_and_syncs_hf_cta(self):
        self._open_model_manager()
        self.page.wait_for_selector(
            '.hub-model-card[data-model-id="deepseek-r1:1.5b"]', timeout=10000
        )

        # Select Ollama model -> locked Ollama runtime, no misleading llama.cpp dropdown
        self.page.click('.hub-model-card[data-model-id="deepseek-r1:1.5b"]')
        self.page.wait_for_selector("#hub-runtime-locked", timeout=10000)
        self.assertEqual(self.page.locator("#hub-runtime-select").count(), 0)
        locked_text = self.page.locator("#hub-runtime-locked").inner_text()
        self.assertIn("Ollama", locked_text)
        self.assertIn("Native registry pull", locked_text)
        helper_text = self.page.locator(".hub-runtime-helper").inner_text()
        self.assertIn("local Ollama engine", helper_text)
        self.assertEqual(
            self.page.locator("#btn-hub-queue-download").inner_text().strip(),
            "Pull with Ollama",
        )

        # Select Hugging Face model -> interactive dropdown, CTA updates and submits chosen runtime
        self.page.click(
            '.hub-model-card[data-model-id="Qwen/Qwen2.5-Coder-7B-Instruct-GGUF"]'
        )
        self.page.wait_for_selector("#hub-runtime-select", timeout=10000)
        self.assertEqual(self.page.locator("#hub-runtime-locked").count(), 0)
        self.assertEqual(
            self.page.locator("#btn-hub-queue-download").inner_text().strip(),
            "Queue Download (llama.cpp)",
        )

        self.page.select_option("#hub-runtime-select", "ollama")
        self.assertEqual(
            self.page.locator("#btn-hub-queue-download").inner_text().strip(),
            "Queue Download (Ollama)",
        )

        self.page.click("#btn-hub-queue-download")
        self.page.wait_for_selector("#hub-panel-queue.active", timeout=10000)
        with self.mock_state.lock:
            enqueue_reqs = [
                a for a in self.mock_state.queue_actions if a.get("action") == "enqueue"
            ]
        self.assertTrue(enqueue_reqs)
        self.assertEqual(enqueue_reqs[-1].get("runtime"), "ollama")

    def test_rapid_search_and_model_switch_discard_stale_responses(self):
        self.mock_state.search_delays_by_query = {"slow": 0.45, "fast": 0.02}
        self.mock_state.search_models_by_query = {
            "slow": [
                {
                    "id": "stale/slow-model-gguf",
                    "name": "Stale Slow Model",
                    "registry": "huggingface",
                    "params": "7B",
                    "downloads": 100,
                    "fit": {"fit_badge": "FITS GPU", "fit_level": "good"},
                }
            ],
            "fast": [
                {
                    "id": "fresh/fast-model-gguf",
                    "name": "Fresh Fast Model",
                    "registry": "huggingface",
                    "params": "3B",
                    "downloads": 9000,
                    "fit": {"fit_badge": "FULL GPU", "fit_level": "good"},
                },
                {
                    "id": "fresh/second-model-gguf",
                    "name": "Fresh Second Model",
                    "registry": "huggingface",
                    "params": "8B",
                    "downloads": 5000,
                    "fit": {"fit_badge": "FULL GPU", "fit_level": "good"},
                },
            ],
        }
        self.mock_state.detail_delays_by_id = {
            "fresh/fast-model-gguf": 0.45,
            "fresh/second-model-gguf": 0.02,
        }
        self.mock_state.detail_models_by_id = {
            "fresh/fast-model-gguf": {
                "id": "fresh/fast-model-gguf",
                "name": "Fresh Fast Model Detail",
                "registry": "huggingface",
                "arch": "llama",
                "num_layers": 24,
                "native_ctx": 8192,
                "quantizations": [],
                "mmproj_files": [],
            },
            "fresh/second-model-gguf": {
                "id": "fresh/second-model-gguf",
                "name": "Fresh Second Model Detail",
                "registry": "huggingface",
                "arch": "llama",
                "num_layers": 32,
                "native_ctx": 16384,
                "quantizations": [],
                "mmproj_files": [],
            },
        }

        self._open_model_manager()
        self.page.wait_for_selector("#hub-model-list .hub-model-card", timeout=10000)

        # Trigger a slow search followed immediately by a fast search
        self.page.evaluate(
            """() => {
                _hubState.query = 'slow';
                loadHubSearch();
                _hubState.query = 'fast';
                loadHubSearch();
            }"""
        )
        self.page.wait_for_selector(
            '.hub-model-card[data-model-id="fresh/fast-model-gguf"]', timeout=10000
        )
        # Wait longer than the slow query delay to confirm stale response does not overwrite list
        self.page.wait_for_timeout(600)
        self.assertEqual(
            self.page.locator(
                '.hub-model-card[data-model-id="fresh/fast-model-gguf"]'
            ).count(),
            1,
        )
        self.assertEqual(
            self.page.locator(
                '.hub-model-card[data-model-id="stale/slow-model-gguf"]'
            ).count(),
            0,
        )

        # Rapidly switch from a slow detail fetch to a fast detail fetch
        self.page.click('.hub-model-card[data-model-id="fresh/fast-model-gguf"]')
        self.page.click('.hub-model-card[data-model-id="fresh/second-model-gguf"]')
        self.page.wait_for_function(
            """() => {
                const t = document.querySelector('#hub-model-inspector .hub-inspector-title');
                return t && t.textContent.trim() === 'Fresh Second Model Detail';
            }""",
            timeout=10000,
        )
        self.page.wait_for_timeout(600)
        self.assertEqual(
            self.page.locator("#hub-model-inspector .hub-inspector-title")
            .inner_text()
            .strip(),
            "Fresh Second Model Detail",
        )

    def test_local_libraries_and_queue_inline_error_retry_and_poller_pause(self):
        self._open_model_manager()

        # Simulate HTTP 500 on /api/hub/watch_folders -> inline error + working Retry
        self.mock_state.watch_folders_get_mode = "http_500_html"
        self.page.click("#hub-tab-local")
        self.page.wait_for_selector("#btn-hub-local-retry", timeout=10000)
        local_err_text = self.page.locator(
            "#hub-indexed-gguf-list .hub-empty-state"
        ).inner_text()
        self.assertIn("Unable to load Local Libraries", local_err_text)
        self.assertNotIn("<!DOCTYPE", local_err_text)
        self.assertNotIn("Unexpected token", local_err_text)

        self.mock_state.watch_folders_get_mode = "ok"
        self.page.click("#btn-hub-local-retry")
        self.page.wait_for_selector(
            "#hub-indexed-gguf-list .hub-local-card", timeout=10000
        )

        # Simulate HTTP 500 on /api/hub/queue -> inline error, poller pauses, Retry resumes
        self.page.click("#hub-tab-queue")
        self.page.wait_for_selector("#hub-queue-list .hub-queue-card", timeout=10000)

        self.mock_state.queue_get_mode = "http_500_html"
        self.page.evaluate("() => loadHubQueue()")
        self.page.wait_for_selector("#btn-hub-queue-retry", timeout=10000)
        queue_err_text = self.page.locator(
            "#hub-queue-list .hub-empty-state"
        ).inner_text()
        self.assertIn("Unable to load Download Queue", queue_err_text)
        self.assertNotIn("<!DOCTYPE", queue_err_text)

        with self.mock_state.lock:
            count_after_err = self.mock_state.queue_get_count
        # Wait > 1 poller interval (1200ms) to confirm polling is paused while failed
        self.page.wait_for_timeout(1500)
        with self.mock_state.lock:
            self.assertEqual(self.mock_state.queue_get_count, count_after_err)

        # Click Retry after recovery -> queue reloads and poller resumes for active jobs
        self.mock_state.queue_get_mode = "ok"
        self.page.click("#btn-hub-queue-retry")
        self.page.wait_for_selector("#hub-queue-list .hub-queue-card", timeout=10000)
        with self.mock_state.lock:
            count_after_retry = self.mock_state.queue_get_count
        self.page.wait_for_timeout(1500)
        with self.mock_state.lock:
            self.assertGreater(self.mock_state.queue_get_count, count_after_retry)

    def test_unlink_watch_folder_disables_button_and_toasts_on_failure(self):
        self._open_model_manager()
        self.page.click("#hub-tab-local")
        self.page.wait_for_selector(".btn-unlink-wf", timeout=10000)
        unlink_btn = self.page.locator(".btn-unlink-wf").first

        # HTTP 500 HTML with delay -> disables while in flight, re-enables, sanitized error toast
        self._clear_toasts()
        self.mock_state.unlink_post_mode = "http_500_html"
        self.mock_state.unlink_post_delay = 0.25
        unlink_btn.click()
        self.assertTrue(unlink_btn.is_disabled())

        self.page.wait_for_selector(".toast-error", timeout=10000)
        self.page.wait_for_function(
            """() => {
                const b = document.querySelector('.btn-unlink-wf');
                return Boolean(b) && !b.disabled;
            }""",
            timeout=10000,
        )
        toast_text = self.page.locator(".toast-error").first.inner_text()
        self.assertIn("Could not unlink watch folder", toast_text)
        self.assertNotIn("<!DOCTYPE", toast_text)
        self.assertNotIn("Unexpected token", toast_text)

        # API { success: false } -> re-enables and displays sanitized API error message
        self._clear_toasts()
        self.mock_state.unlink_post_mode = "api_error"
        self.mock_state.unlink_post_delay = 0.0
        unlink_btn.click()
        self.page.wait_for_selector(".toast-error", timeout=10000)
        self.assertIn(
            "Failed to remove watch folder",
            self.page.locator(".toast-error").first.inner_text(),
        )
        self.assertFalse(unlink_btn.is_disabled())

    def test_queue_completion_refreshes_libraries_mutes_badge_and_opens_chat(self):
        self._open_model_manager()
        self.page.click("#hub-tab-queue")
        self.page.wait_for_selector("#hub-queue-list .hub-queue-card", timeout=10000)

        # Active job is downloading -> badge shows 1 and is not muted
        badge = self.page.locator("#hub-queue-count-badge")
        self.assertEqual(badge.inner_text().strip(), "1")
        self.assertFalse(
            badge.evaluate("el => el.classList.contains('hub-tab-count-muted')")
        )

        self._clear_toasts()
        with self.mock_state.lock:
            wf_before = self.mock_state.watch_folders_get_count
            pf_before = self.mock_state.preflight_get_count
            self.mock_state.queue_jobs = [
                {
                    "job_id": "job-1",
                    "model_id": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF",
                    "quantization": "Q4_K_M",
                    "runtime": "llama.cpp",
                    "status": "completed",
                    "progress_pct": 100.0,
                    "files": [
                        {
                            "filename": "qwen2.5-coder-7b-q4_k_m.gguf",
                            "downloaded_bytes": 4700000000,
                            "size_bytes": 4700000000,
                            "status": "completed",
                            "sha256_verified": True,
                        }
                    ],
                },
                {
                    "job_id": "job-2",
                    "model_id": "meta-llama/Llama-3.2-3B-GGUF",
                    "quantization": "Q4_K_M",
                    "runtime": "llama.cpp",
                    "status": "error",
                    "progress_pct": 12.0,
                    "error": "Connection reset",
                    "files": [],
                },
            ]

        # Wait for poller or trigger next poll -> transitions job-1 to completed
        self.page.evaluate("() => loadHubQueue()")
        self.page.wait_for_selector(".hub-queue-card .btn-q-use-chat", timeout=10000)
        self.page.wait_for_selector(".toast-success", timeout=10000)

        # Badge strictly shows 0 (active-only) with muted styling even though 2 historical cards remain
        self.assertEqual(badge.inner_text().strip(), "0")
        self.assertTrue(
            badge.evaluate("el => el.classList.contains('hub-tab-count-muted')")
        )

        # Watch folders and installed models refreshed automatically without dismissing card
        with self.mock_state.lock:
            wf_after = self.mock_state.watch_folders_get_count
            pf_after = self.mock_state.preflight_get_count
        self.assertEqual(wf_after, wf_before + 1)
        self.assertEqual(pf_after, pf_before + 1)

        # Completed card shows inline ready copy, Use in Chat, and Dismiss
        completed_card = self.page.locator(".hub-queue-card-completed").first
        card_text = completed_card.inner_text()
        self.assertIn("Added to Local Libraries and ready in Chat", card_text)
        self.assertIn("Use in Chat", card_text)
        self.assertIn("Dismiss", card_text)

        # Model Ready toast appears with Open Chat action
        toast_text = self.page.locator(".toast-success").first.inner_text()
        self.assertIn("Model Ready", toast_text)
        self.assertIn("Open Chat", toast_text)

        # Polling again does NOT trigger redundant disk scans for the already-completed job
        self.page.evaluate("() => loadHubQueue()")
        self.page.wait_for_timeout(150)
        with self.mock_state.lock:
            self.assertEqual(self.mock_state.watch_folders_get_count, wf_after)
            self.assertEqual(self.mock_state.preflight_get_count, pf_after)

        # Clicking Use in Chat switches to the downloaded model and navigates to Chat
        completed_card.locator(".btn-q-use-chat").click()
        self.page.wait_for_function(
            "() => document.querySelector('.nav-item[data-tab=\"chat\"]')?.classList.contains('active')",
            timeout=10000,
        )
        with self.mock_state.lock:
            self.assertIn(
                "qwen2.5-coder-7b-q4_k_m.gguf", self.mock_state.switched_models
            )

    def test_enqueue_button_double_click_lock_and_already_in_queue_state(self):
        self._open_model_manager()
        self.page.wait_for_selector(
            '.hub-model-card[data-model-id="Qwen/Qwen2.5-Coder-7B-Instruct-GGUF"]',
            timeout=10000,
        )
        self.page.click(
            '.hub-model-card[data-model-id="Qwen/Qwen2.5-Coder-7B-Instruct-GGUF"]'
        )
        self.page.wait_for_selector("#btn-hub-queue-download", timeout=10000)

        # Slow failing POST -> rapid double-click sends only 1 enqueue request and re-enables in finally
        self._clear_toasts()
        self.mock_state.queue_post_mode = "http_500"
        self.mock_state.queue_post_delay = 0.35
        with self.mock_state.lock:
            self.mock_state.queue_actions.clear()

        self.page.evaluate(
            """() => {
                const btn = document.getElementById('btn-hub-queue-download');
                btn.click();
                btn.click();
            }"""
        )
        btn = self.page.locator("#btn-hub-queue-download")
        self.assertTrue(btn.is_disabled())
        self.assertEqual(btn.inner_text().strip(), "Queueing download...")

        self.page.wait_for_selector(".toast-error", timeout=10000)
        self.page.wait_for_function(
            """() => {
                const b = document.getElementById('btn-hub-queue-download');
                return Boolean(b) && !b.disabled;
            }""",
            timeout=10000,
        )
        self.assertEqual(btn.inner_text().strip(), "Queue Download (llama.cpp)")
        with self.mock_state.lock:
            enqueue_reqs = [
                a for a in self.mock_state.queue_actions if a.get("action") == "enqueue"
            ]
        self.assertEqual(len(enqueue_reqs), 1)

        # Active job matching (model_id, quantization, runtime) disables button with Already in Queue
        with self.mock_state.lock:
            self.mock_state.queue_jobs = [
                {
                    "job_id": "job-active-1",
                    "model_id": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF",
                    "quantization": "Q4_K_M",
                    "runtime": "llama.cpp",
                    "status": "downloading",
                    "progress_pct": 20.0,
                    "files": [],
                }
            ]
        self.page.evaluate("() => loadHubQueue()")
        self.page.wait_for_function(
            """() => {
                const b = document.getElementById('btn-hub-queue-download');
                return Boolean(b) && b.disabled && b.textContent.trim() === 'Already in Queue';
            }""",
            timeout=10000,
        )

        # Switching runtime to ollama re-enables the button for that distinct runtime
        self.page.select_option("#hub-runtime-select", "ollama")
        self.assertFalse(btn.is_disabled())
        self.assertEqual(btn.inner_text().strip(), "Queue Download (Ollama)")


if __name__ == "__main__":
    unittest.main()
