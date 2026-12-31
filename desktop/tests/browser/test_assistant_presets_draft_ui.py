"""Playwright browser E2E tests for draft-safe Agency role cloning, live checklist merge, and reasoning_effort preview."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

import desktop.bridge_server as bridge_server  # noqa: E402

try:
    from playwright.sync_api import sync_playwright

    HAS_PLAYWRIGHT = True
except Exception:
    sync_playwright = None
    HAS_PLAYWRIGHT = False


class TestAssistantPresetEditorDraftCloneAndChecklistMergeUI(unittest.TestCase):
    """Browser E2E tests for draft-safe Agency role cloning, live checklist merge, and reasoning_effort preview."""

    def test_agency_clone_draft_revert_checklist_merge_and_reasoning_preview(self):
        if not HAS_PLAYWRIGHT or sync_playwright is None:
            self.skipTest("playwright is not installed in this environment")

        tmpdir = tempfile.TemporaryDirectory()
        db_path = Path(tmpdir.name) / "draft_clone_presets.db"
        store = bridge_server.AssistantPresetStore(db_path=db_path)
        existing_preset = store.create_preset(
            {
                "name": "Code Reviewer",
                "description": "Reviews pull requests carefully",
                "base_model": "llama3.2:latest",
                "system_prompt": "Inspect PR diffs for bugs and regressions.",
                "temperature": 0.25,
                "top_p": 0.85,
                "max_tokens": 4096,
                "reasoning_effort": "high",
                "collection_ids": ["col_arch"],
                "mcp_server_names": ["github"],
            }
        )
        other_preset = store.create_preset(
            {
                "name": "Docs Writer",
                "description": "Writes concise docs",
                "base_model": "auto",
                "system_prompt": "Write clear documentation.",
                "reasoning_effort": "low",
                "collection_ids": ["col_sec"],
                "mcp_server_names": ["filesystem"],
            }
        )

        agency_roles = {
            "security-auditor": {
                "id": "security-auditor",
                "name": "Security Auditor",
                "short_alias": "security",
                "division": "Engineering",
                "description": "Audits code and architecture for security risks",
                "system_prompt": "Review code changes for injection, auth, and state bugs before suggesting fixes.",
            }
        }

        request_log = []
        fetch_gates = {"collections": None, "mcp": None}
        server_state = {
            "collections": [
                {"id": "col_arch", "name": "Architecture Docs"},
                {"id": "col_sec", "name": "Security Runbooks"},
            ],
            "mcps": [
                {"name": "github", "enabled": True},
                {"name": "filesystem", "enabled": True},
            ],
        }

        ui_dir = REPO_ROOT / "desktop" / "ui"
        mime_map = {
            ".html": "text/html; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".json": "application/json",
            ".woff2": "font/woff2",
        }

        class _DraftCloneHandler(bridge_server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def _send_json(self, payload, status=200):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                parsed = bridge_server.urllib.parse.urlparse(self.path)
                path = parsed.path
                q = bridge_server.urllib.parse.parse_qs(parsed.query)
                if path == "/api/presets":
                    return self._send_json(
                        {"success": True, "presets": store.list_presets()}
                    )
                if path == "/api/agents/catalog":
                    aid = (q.get("id", [""])[0] or "").strip()
                    if aid:
                        ag = agency_roles.get(aid)
                        if ag:
                            return self._send_json({"success": True, "agent": ag})
                        return self._send_json(
                            {"success": False, "error": "Not found"}, status=404
                        )
                    return self._send_json(
                        {"success": True, "agents": list(agency_roles.values())}
                    )
                if path == "/api/models":
                    return self._send_json(
                        {
                            "success": True,
                            "models": [
                                {"name": "llama3.2:latest", "size": 2_000_000_000}
                            ],
                        }
                    )
                if path == "/api/rag/collections":
                    gate = fetch_gates["collections"]
                    if gate is not None:
                        gate.wait(timeout=5.0)
                    return self._send_json(
                        {
                            "success": True,
                            "collections": list(server_state["collections"]),
                        }
                    )
                if path in ("/api/mcp/list", "/api/mcp/servers"):
                    gate = fetch_gates["mcp"]
                    if gate is not None:
                        gate.wait(timeout=5.0)
                    return self._send_json(
                        {"success": True, "servers": list(server_state["mcps"])}
                    )
                if path.startswith("/api/"):
                    return self._send_json({"success": True})

                rel = "index.html" if path in ("/", "") else path.lstrip("/")
                target = (ui_dir / rel).resolve()
                if not target.is_file() or not str(target).startswith(
                    str(ui_dir.resolve())
                ):
                    self.send_response(404)
                    self.end_headers()
                    return
                body = target.read_bytes()
                self.send_response(200)
                self.send_header(
                    "Content-Type",
                    mime_map.get(target.suffix.lower(), "application/octet-stream"),
                )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                parsed = bridge_server.urllib.parse.urlparse(self.path)
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                body = json.loads(raw.decode("utf-8"))
                request_log.append(("POST", parsed.path, body))
                if parsed.path == "/api/presets":
                    created = store.create_preset(body)
                    return self._send_json(
                        {"success": True, "preset": created}, status=201
                    )
                if parsed.path == "/api/presets/import":
                    mode = str(body.get("conflict_mode") or "skip")
                    payload = body.get("presets", body)
                    res = store.import_presets(payload, conflict_mode=mode)
                    return self._send_json(res, status=200)
                return self._send_json({"success": True})

            def do_PUT(self):
                parsed = bridge_server.urllib.parse.urlparse(self.path)
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                body = json.loads(raw.decode("utf-8"))
                request_log.append(("PUT", parsed.path, body))
                pid = parsed.path.rsplit("/", 1)[-1]
                updated = store.update_preset(pid, body)
                return self._send_json({"success": True, "preset": updated}, status=200)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _DraftCloneHandler)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as pw:
                launch_kwargs = {
                    "headless": True,
                    "args": ["--no-sandbox", "--disable-gpu"],
                }
                chrome_bin = Path("/usr/bin/google-chrome")
                if chrome_bin.exists():
                    launch_kwargs["executable_path"] = str(chrome_bin)
                browser = pw.chromium.launch(**launch_kwargs)
                try:
                    context = browser.new_context(
                        viewport={"width": 1440, "height": 900},
                        bypass_csp=True,
                    )
                    page = context.new_page()
                    page.goto(f"http://127.0.0.1:{port}/index.html", wait_until="load")
                    page.evaluate(
                        """() => {
                            for (const id of ["startup-resource-overlay", "preflight-modal", "onboarding-modal"]) {
                                const el = document.getElementById(id);
                                if (el) { el.classList.add("hidden"); el.style.display = "none"; }
                            }
                        }"""
                    )
                    page.wait_for_function(
                        "(presetId) => typeof openPresetEditorDrawer === 'function' && Array.isArray(assistantPresets) && assistantPresets.some((p) => p.id === presetId)",
                        arg=existing_preset["id"],
                        timeout=5000,
                    )

                    # 1. Open saved preset "Code Reviewer" and clone an Agency role -> new draft + Revert
                    page.evaluate(
                        f"() => openPresetEditorDrawer(assistantPresets.find(p => p.id === '{existing_preset['id']}'))"
                    )
                    page.wait_for_function(
                        "(presetId) => document.getElementById('preset-field-id')?.value === presetId",
                        arg=existing_preset["id"],
                        timeout=5000,
                    )

                    self.assertEqual(
                        page.locator("#preset-field-id").input_value(),
                        existing_preset["id"],
                    )
                    self.assertEqual(
                        (
                            page.locator("#preset-editor-title").text_content() or ""
                        ).strip(),
                        "Edit Assistant Preset",
                    )
                    self.assertTrue(page.locator("#btn-preset-delete").is_visible())
                    self.assertFalse(
                        page.locator("#preset-cloned-draft-banner").is_visible()
                    )

                    # Clone "Security Auditor" from Agency picker
                    page.click("#btn-preset-clone-agency")
                    page.wait_for_selector(
                        '#preset-agency-picker-list [data-agency-id="security-auditor"]',
                        timeout=5000,
                    )
                    page.click(
                        '#preset-agency-picker-list [data-agency-id="security-auditor"]'
                    )
                    page.wait_for_selector(
                        "#preset-cloned-draft-banner:not(.hidden)", timeout=5000
                    )

                    self.assertEqual(
                        page.locator("#preset-field-id").input_value(),
                        "",
                        "Cloning an Agency role while editing must clear #preset-field-id",
                    )
                    self.assertEqual(
                        (
                            page.locator("#preset-editor-title").text_content() or ""
                        ).strip(),
                        "New Assistant Preset",
                    )
                    self.assertFalse(page.locator("#btn-preset-delete").is_visible())
                    self.assertFalse(page.locator("#btn-preset-duplicate").is_visible())
                    self.assertFalse(
                        page.locator("#btn-preset-export-single").is_visible()
                    )
                    self.assertTrue(
                        page.locator("#preset-cloned-draft-banner").is_visible()
                    )
                    banner_text = (
                        page.locator("#preset-cloned-draft-text").text_content() or ""
                    )
                    self.assertIn("Code Reviewer", banner_text)
                    self.assertEqual(
                        page.locator("#preset-field-name").input_value(),
                        "Security Auditor",
                    )

                    # Click Revert and verify every pre-clone field & edit mode are restored
                    page.click("#btn-preset-revert-clone")
                    page.wait_for_function(
                        "(presetId) => document.getElementById('preset-field-id')?.value === presetId",
                        arg=existing_preset["id"],
                        timeout=5000,
                    )
                    self.assertEqual(
                        page.locator("#preset-field-id").input_value(),
                        existing_preset["id"],
                    )
                    self.assertEqual(
                        (
                            page.locator("#preset-editor-title").text_content() or ""
                        ).strip(),
                        "Edit Assistant Preset",
                    )
                    self.assertTrue(page.locator("#btn-preset-delete").is_visible())
                    self.assertFalse(
                        page.locator("#preset-cloned-draft-banner").is_visible()
                    )
                    self.assertEqual(
                        page.locator("#preset-field-name").input_value(),
                        "Code Reviewer",
                    )
                    self.assertEqual(
                        page.locator("#preset-field-description").input_value(),
                        "Reviews pull requests carefully",
                    )
                    self.assertEqual(
                        page.locator("#preset-field-reasoning-effort").input_value(),
                        "high",
                    )

                    # Clone again and Save -> must POST new preset and leave Code Reviewer untouched
                    page.click("#btn-preset-clone-agency")
                    page.wait_for_selector(
                        '#preset-agency-picker-list [data-agency-id="security-auditor"]',
                        timeout=5000,
                    )
                    page.click(
                        '#preset-agency-picker-list [data-agency-id="security-auditor"]'
                    )
                    page.wait_for_selector(
                        "#preset-cloned-draft-banner:not(.hidden)", timeout=5000
                    )
                    page.click("#btn-preset-save")
                    page.wait_for_function(
                        "() => Array.isArray(assistantPresets) && assistantPresets.some((p) => p.name === 'Security Auditor')",
                        timeout=5000,
                    )

                    post_preset_calls = [
                        r
                        for r in request_log
                        if r[0] == "POST" and r[1] == "/api/presets"
                    ]
                    put_preset_calls = [r for r in request_log if r[0] == "PUT"]
                    self.assertEqual(len(post_preset_calls), 1)
                    self.assertEqual(len(put_preset_calls), 0)
                    orig_after = store.get_preset(existing_preset["id"])
                    self.assertEqual(orig_after["name"], "Code Reviewer")
                    self.assertEqual(
                        orig_after["system_prompt"],
                        "Inspect PR diffs for bugs and regressions.",
                    )
                    self.assertTrue(
                        any(
                            p["name"] == "Security Auditor"
                            for p in store.list_presets()
                        )
                    )

                    # 2. Early checklist toggles survive slow background refresh
                    gate_col = threading.Event()
                    gate_mcp = threading.Event()
                    fetch_gates["collections"] = gate_col
                    fetch_gates["mcp"] = gate_mcp
                    server_state["collections"].append(
                        {"id": "col_new", "name": "Runbook Updates"}
                    )
                    server_state["mcps"].append({"name": "slack", "enabled": True})

                    page.evaluate(
                        f"() => openPresetEditorDrawer(assistantPresets.find(p => p.id === '{existing_preset['id']}'))"
                    )
                    page.wait_for_selector(
                        "#preset-collections-sync-status:not(.hidden)", timeout=5000
                    )
                    self.assertTrue(
                        page.locator("#preset-collections-sync-status").is_visible()
                    )

                    # Toggle checkboxes while background fetches are still pending
                    page.locator(
                        '#preset-collections-list input[value="col_arch"]'
                    ).uncheck()
                    page.locator(
                        '#preset-collections-list input[value="col_sec"]'
                    ).check()
                    page.locator('#preset-mcp-list input[value="github"]').uncheck()
                    page.locator('#preset-mcp-list input[value="filesystem"]').check()

                    # Release background fetches
                    gate_col.set()
                    gate_mcp.set()
                    page.wait_for_selector(
                        '#preset-collections-list input[value="col_new"]', timeout=5000
                    )
                    page.wait_for_selector(
                        '#preset-mcp-list input[value="slack"]', timeout=5000
                    )
                    page.wait_for_selector(
                        "#preset-collections-sync-status.hidden",
                        state="attached",
                        timeout=5000,
                    )

                    self.assertFalse(
                        page.locator("#preset-collections-sync-status").is_visible()
                    )
                    self.assertFalse(
                        page.locator(
                            '#preset-collections-list input[value="col_arch"]'
                        ).is_checked()
                    )
                    self.assertTrue(
                        page.locator(
                            '#preset-collections-list input[value="col_sec"]'
                        ).is_checked()
                    )
                    self.assertFalse(
                        page.locator(
                            '#preset-mcp-list input[value="github"]'
                        ).is_checked()
                    )
                    self.assertTrue(
                        page.locator(
                            '#preset-mcp-list input[value="filesystem"]'
                        ).is_checked()
                    )

                    # 3. Monotonic open token ignores late responses from earlier drawer open
                    stale_gate = threading.Event()
                    fetch_gates["collections"] = stale_gate
                    fetch_gates["mcp"] = stale_gate
                    page.evaluate(
                        f"() => openPresetEditorDrawer(assistantPresets.find(p => p.id === '{existing_preset['id']}'))"
                    )
                    page.wait_for_selector(
                        "#preset-collections-sync-status:not(.hidden)", timeout=5000
                    )
                    # Open another preset immediately with ungated fetches
                    fetch_gates["collections"] = None
                    fetch_gates["mcp"] = None
                    page.evaluate(
                        f"() => openPresetEditorDrawer(assistantPresets.find(p => p.id === '{other_preset['id']}'))"
                    )
                    page.wait_for_function(
                        "() => document.getElementById('preset-field-name')?.value === 'Docs Writer'",
                        timeout=5000,
                    )
                    # The test owns the response gate. Release it before waiting
                    # for the drawer's async checklist refresh to settle.
                    stale_gate.set()
                    page.locator("#preset-collections-sync-status").wait_for(
                        state="hidden", timeout=5000
                    )
                    page.locator("#preset-mcp-sync-status").wait_for(
                        state="hidden", timeout=5000
                    )
                    page.wait_for_timeout(
                        200
                    )  # allow-fixed-wait: negative timing check ensuring late stale fetch response does not overwrite active preset
                    self.assertEqual(
                        page.locator("#preset-field-name").input_value(),
                        "Docs Writer",
                    )
                    self.assertTrue(
                        page.locator(
                            '#preset-collections-list input[value="col_sec"]'
                        ).is_checked()
                    )
                    self.assertFalse(
                        page.locator(
                            '#preset-collections-list input[value="col_arch"]'
                        ).is_checked()
                    )

                    # 4. Import preview renders Reasoning metadata for non-default values and persists it
                    import_file = Path(tmpdir.name) / "reasoning_presets.json"
                    import_file.write_text(
                        json.dumps(
                            {
                                "schema_version": 1,
                                "format": "hugur-assistant-presets",
                                "presets": [
                                    {
                                        "name": "Deep Reasoner",
                                        "base_model": "llama3.2:latest",
                                        "system_prompt": "Think deeply.",
                                        "reasoning_effort": "high",
                                    },
                                    {
                                        "name": "Default Effort Preset",
                                        "base_model": "auto",
                                        "system_prompt": "Standard.",
                                    },
                                ],
                            }
                        ),
                        encoding="utf-8",
                    )
                    page.set_input_files("#preset-import-file-input", str(import_file))
                    page.wait_for_selector(
                        "#preset-import-preview-panel:not(.hidden)", timeout=5000
                    )
                    page.wait_for_function(
                        "() => document.querySelectorAll('#preset-import-list .preset-import-row').length === 2",
                        timeout=5000,
                    )

                    rows = page.locator("#preset-import-list .preset-import-row")
                    self.assertEqual(rows.count(), 2)
                    first_row_text = rows.nth(0).text_content() or ""
                    second_row_text = rows.nth(1).text_content() or ""
                    self.assertIn("Reasoning: High", first_row_text)
                    self.assertNotIn("Reasoning:", second_row_text)

                    page.click("#btn-preset-import-confirm")
                    page.wait_for_function(
                        "() => Array.isArray(assistantPresets) && assistantPresets.some((p) => p.name === 'Deep Reasoner') && assistantPresets.some((p) => p.name === 'Default Effort Preset')",
                        timeout=5000,
                    )
                    by_name = {p["name"]: p for p in store.list_presets()}
                    self.assertEqual(
                        by_name["Deep Reasoner"]["reasoning_effort"], "high"
                    )
                    self.assertEqual(
                        by_name["Default Effort Preset"]["reasoning_effort"], "auto"
                    )
                finally:
                    browser.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            tmpdir.cleanup()


if __name__ == "__main__":
    unittest.main()
