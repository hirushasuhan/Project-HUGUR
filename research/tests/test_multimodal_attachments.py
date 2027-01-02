import base64
import io
import json
import shutil
import socket
import struct
import subprocess
import threading
import unittest

try:
    from research.tests._desktop_sources import (
        read_desktop_bridge_py,
        read_desktop_ui_js,
    )
except ImportError:
    try:
        from tests._desktop_sources import (
            read_desktop_bridge_py,
            read_desktop_ui_js,
        )
    except ImportError:
        from _desktop_sources import (
            read_desktop_bridge_py,
            read_desktop_ui_js,
        )
import urllib.error
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parents[2]

import desktop.attachment_vault as attachment_vault  # noqa: E402
import desktop.bridge_server as bridge_server  # noqa: E402
from research import cloud_ai  # noqa: E402


def _extract_js_function(source: str, func_name: str) -> str:
    """Extract a top-level JS function declaration (sync or async) ending with column-0 '}'."""
    for prefix in (f"\nasync function {func_name}(", f"\nfunction {func_name}("):
        idx = source.find(prefix)
        if idx != -1:
            start = idx + 1
            break
    else:
        raise AssertionError(
            f"Could not find JS function {func_name} in desktop/ui/app.js"
        )
    end = source.find("\n}", start)
    if end == -1:
        raise AssertionError(
            f"Could not find closing brace for JS function {func_name}"
        )
    return source[start : end + 2]


def _run_node_harness(script: str) -> dict:
    node_bin = shutil.which("node")
    if not node_bin:
        raise unittest.SkipTest("node binary not available in test environment")
    proc = subprocess.run(
        [node_bin, "-"],
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"Node harness failed (exit {proc.returncode}):\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
        )
    return json.loads(proc.stdout.strip())


def _make_minimal_png(width: int = 800, height: int = 600) -> bytes:
    """Create a minimal valid PNG header with IHDR width/height."""
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr_chunk = (
        struct.pack(">I", len(ihdr_data)) + b"IHDR" + ihdr_data + b"\x00\x00\x00\x00"
    )
    iend_chunk = struct.pack(">I", 0) + b"IEND" + b"\x00\x00\x00\x00"
    return b"\x89PNG\r\n\x1a\n" + ihdr_chunk + iend_chunk


def _make_xlsx_bytes(sheet_count: int = 8) -> bytes:
    """Create a minimal in-memory .xlsx archive with N sheets."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "xl/sharedStrings.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<si><t>Quarter</t></si><si><t>Budget</t></si>"
            "</sst>",
        )
        for idx in range(1, sheet_count + 1):
            z.writestr(
                f"xl/worksheets/sheet{idx}.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<sheetData>"
                f'<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1"><v>{idx * 100}</v></c></row>'
                "</sheetData></worksheet>",
            )
    return buf.getvalue()


class TestMultimodalAttachments(unittest.TestCase):
    def setUp(self):
        bridge_server._OLLAMA_VISION_CACHE.clear()

    def test_known_vision_models_recognized_and_negative_controls(self):
        # Modern local & cloud vision models must be recognized without llava/moondream
        for name in (
            "gemma3:12b",
            "gemma3:4b",
            "qwen2.5vl:7b",
            "minicpm-v:8b",
            "pixtral:12b",
            "llama4:scout",
            "gemini-2.5-flash",
            "gpt-4o",
            "claude-3-7-sonnet",
        ):
            self.assertTrue(
                bridge_server.model_supports_vision(name, probe_ollama=False),
                f"Expected vision support for {name}",
            )

        # Negative controls: text-only & pure image-gen models must return False
        for non_vision in (
            "llama3.2:3b",
            "qwen2.5-coder:7b",
            "deepseek-r1:8b",
            "imagen-3.0-generate-002",
            "dall-e-3",
            "sd-turbo",
            "flux-schnell",
        ):
            self.assertFalse(
                bridge_server.model_supports_vision(non_vision, probe_ollama=False),
                f"Expected NO vision support for {non_vision}",
            )

    def test_ollama_show_metadata_enables_unknown_vision_model(self):
        fake_resp = mock.MagicMock()
        fake_resp.read.return_value = json.dumps(
            {
                "capabilities": ["completion", "vision"],
                "details": {"families": ["custom-arch"]},
            }
        ).encode("utf-8")
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.__exit__.return_value = False

        with mock.patch("urllib.request.urlopen", return_value=fake_resp):
            self.assertTrue(
                bridge_server.model_supports_vision(
                    "custom-local-mm:latest", probe_ollama=True
                )
            )

    def test_is_vision_model_installed_accepts_cloud_vision_when_online(self):
        with (
            mock.patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=(
                    [{"name": "llama3.2:3b", "supports_vision": False}],
                    False,
                ),
            ),
            mock.patch.object(bridge_server, "is_internet_enabled", return_value=True),
            mock.patch.object(
                bridge_server,
                "list_available_cloud_models",
                return_value=[{"model": "gemini-2.5-flash", "has_key": True}],
            ),
            mock.patch.object(
                bridge_server,
                "load_cloud_config",
                return_value={"configured_models": []},
            ),
        ):
            self.assertTrue(bridge_server.is_vision_model_installed())

        # Negative control: when offline, cloud vision model does not unlock vision
        with (
            mock.patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=(
                    [{"name": "llama3.2:3b", "supports_vision": False}],
                    False,
                ),
            ),
            mock.patch.object(bridge_server, "is_internet_enabled", return_value=False),
        ):
            self.assertFalse(bridge_server.is_vision_model_installed())

    def test_parse_image_returns_base64_mime_and_tokens(self):
        png_bytes = _make_minimal_png(1024, 768)
        with mock.patch.object(
            bridge_server, "is_vision_model_installed", return_value=True
        ):
            res = bridge_server.parse_uploaded_file_content("screenshot.png", png_bytes)

        self.assertTrue(res["success"])
        self.assertEqual(res["type"], "image")
        self.assertEqual(res["mime_type"], "image/png")
        self.assertEqual(
            res["image_base64"], base64.b64encode(png_bytes).decode("ascii")
        )
        self.assertGreater(res["estimated_tokens"], 0)
        self.assertFalse(res["truncated"])
        self.assertEqual(res["truncation_reason"], "")

    def test_parse_image_blocked_without_vision_model(self):
        png_bytes = _make_minimal_png(320, 240)
        with mock.patch.object(
            bridge_server, "is_vision_model_installed", return_value=False
        ):
            res = bridge_server.parse_uploaded_file_content("screenshot.png", png_bytes)

        self.assertFalse(res["success"])
        self.assertEqual(res["code"], "VISION_MODEL_REQUIRED")

    def test_parse_xlsx_reports_sheet_truncation_metadata(self):
        xlsx_bytes = _make_xlsx_bytes(sheet_count=8)
        res = bridge_server.parse_uploaded_file_content("q4-budget.xlsx", xlsx_bytes)

        self.assertTrue(res["success"])
        self.assertTrue(res["truncated"])
        self.assertEqual(res["total_sheets"], 8)
        self.assertEqual(res["parsed_sheets"], 3)
        self.assertIn("3 of 8 sheets", res["truncation_reason"])
        self.assertGreater(res["estimated_tokens"], 0)

    def test_parse_large_text_reports_char_truncation_metadata(self):
        big_text = ("A" * 45000).encode("utf-8")
        res = bridge_server.parse_uploaded_file_content(
            "long-report.txt", big_text, max_chars=40000
        )

        self.assertTrue(res["success"])
        self.assertTrue(res["truncated"])
        self.assertEqual(res["char_count"], 40000)
        self.assertIn("40,000", res["truncation_reason"])
        self.assertEqual(res["estimated_tokens"], 10000)

    def test_parse_pdf_uses_structured_parser_when_available_and_falls_back(self):
        # 1. Structured parser path
        with mock.patch.object(
            attachment_vault,
            "_extract_pdf_text_structured",
            return_value=(
                "Structured PDF Content Page 1",
                [
                    {
                        "title": "Page 1",
                        "page": 1,
                        "text": "Structured PDF Content Page 1",
                    }
                ],
                1,
            ),
        ):
            res = bridge_server.parse_uploaded_file_content(
                "report.pdf", b"%PDF-1.4 dummy"
            )
        self.assertTrue(res["success"])
        self.assertEqual(res["content"], "Structured PDF Content Page 1")
        self.assertFalse(res["truncated"])

        # 2. Fallback stream regex path when structured parsers return None
        raw_pdf = b"%PDF-1.4\nstream\n(Fallback PDF Text) Tj\nendstream\n%%EOF"
        with mock.patch.object(
            attachment_vault, "_extract_pdf_text_structured", return_value=None
        ):
            res_fb = bridge_server.parse_uploaded_file_content("fallback.pdf", raw_pdf)
        self.assertTrue(res_fb["success"])
        self.assertIn("Fallback PDF Text", res_fb["content"])

    def test_cloud_ai_call_sites_forward_images_parameter(self):
        src = read_desktop_bridge_py()
        # Verify all 4 chat-path query_cloud_ai call sites forward images=images_for_ollama
        self.assertGreaterEqual(src.count("images=images_for_ollama or None"), 4)

    # ------------------------------------------------------------------
    # PR #153 Contract Compatibility & T65 Security Negative Controls
    # ------------------------------------------------------------------

    def test_pr153_shared_attachment_contract_fields_and_vision_alias(self):
        # gemma3:1b is text-only and must be excluded; PR #153 alias must match
        self.assertFalse(
            bridge_server.model_supports_vision("gemma3:1b", probe_ollama=False)
        )
        self.assertFalse(
            bridge_server.is_model_vision_capable("gemma3:1b", allow_ollama_probe=False)
        )
        self.assertTrue(
            bridge_server.is_model_vision_capable(
                "gemma3:12b", allow_ollama_probe=False
            )
        )

        xlsx_bytes = _make_xlsx_bytes(sheet_count=5)
        res = bridge_server.parse_uploaded_file_content("budget.xlsx", xlsx_bytes)
        self.assertTrue(res["success"])
        self.assertEqual(res["token_estimate"], res["estimated_tokens"])
        self.assertEqual(res["sheet_count"], 5)
        self.assertEqual(res["total_sheets"], 5)
        self.assertEqual(res["page_count"], 0)
        self.assertEqual(res["fit_mode"], "inline")
        self.assertEqual(res["recommended_fit_mode"], "inline")
        self.assertFalse(res["exceeds_window"])
        self.assertFalse(res["vault_saved"])

        # Verify POST /api/chat/parse_file returns PR #153 vault-backed shared envelope fields
        import tempfile

        from desktop.attachment_vault import AttachmentVault

        server = ThreadingHTTPServer(("127.0.0.1", 0), bridge_server.PAIBridgeHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_vault = AttachmentVault(root_dir=tmpdir)
                with mock.patch.object(
                    bridge_server, "get_attachment_vault", return_value=tmp_vault
                ):
                    payload = json.dumps(
                        {
                            "name": "notes.txt",
                            "size": 12,
                            "mime_type": "text/plain",
                            "session_id": "sess-153-compat",
                            "model": "llama3.2:3b",
                            "source": "picker",
                            "base64": base64.b64encode(b"hello world!").decode("ascii"),
                        }
                    ).encode("utf-8")
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/chat/parse_file",
                        data=payload,
                        method="POST",
                        headers={
                            "Content-Type": "application/json",
                            "X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN,
                        },
                    )
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(data["success"])
            self.assertEqual(data["session_id"], "sess-153-compat")
            self.assertEqual(data["source"], "picker")
            self.assertTrue(data["attachment_id"])
            self.assertIsInstance(data["thumbnail_url"], str)
            self.assertIsInstance(data["preview_url"], str)
            self.assertTrue(data["vault_saved"])
            self.assertEqual(data["token_estimate"], data["estimated_tokens"])
            self.assertGreaterEqual(data["context_window"], 2048)
            self.assertIsInstance(data["exceeds_window"], bool)
        finally:
            server.shutdown()
            server.server_close()

    def test_negative_control_svg_script_and_filename_dom_injection(self):
        # 1. Backend must never classify SVG payloads as raster images
        svg_payload = (
            b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"></svg>'
        )
        with mock.patch.object(
            bridge_server, "is_vision_model_installed", return_value=True
        ):
            res = bridge_server.parse_uploaded_file_content("evil.svg", svg_payload)
        self.assertNotEqual(res.get("type"), "image")
        self.assertIsNone(res.get("image_base64"))

        # 2. Frontend sanitizer and tray/message renderers must reject SVG/JS URIs
        #    and HTML-escape malicious filenames and truncation reasons
        app_js = read_desktop_ui_js()
        markdown_core_js_path = str(_REPO_ROOT / "desktop" / "ui" / "markdown_core.js")
        funcs = "\n".join(
            _extract_js_function(app_js, fn)
            for fn in (
                "escapeHtml",
                "formatBytes",
                "formatTokenCount",
                "getActiveModelContextWindow",
                "getAttachmentTokenEstimate",
                "isSafeImageDataUrl",
                "getAttachmentThumbnailUrl",
                "getAttachmentTypeIconSvg",
                "getTruncationShortLabel",
                "_assertSafeA11yAttrName",
                "_markSvgDecorativeHtml",
                "renderAccessibleIconButtonHtml",
                "renderChatAttachmentsTray",
                "renderAttachmentsHtml",
            )
        )
        harness = f"""
const fs = require('fs');
const vm = require('vm');
const trayEl = {{ innerHTML: '', classList: {{ add(){{}}, remove(){{}}, toggle(){{}} }}, querySelectorAll() {{ return []; }} }};
const ctx = {{
  window: {{}},
  chatAttachmentsTray: trayEl,
  document: {{
    createElement() {{ return {{ textContent: '', get innerHTML() {{ return String(this.textContent).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;'); }} }}; }},
    getElementById(id) {{ return id === 'chatAttachmentsTray' ? trayEl : null; }}
  }},
  activeModel: 'gemma3:12b',
  serverContextWindow: 32768,
  currentChatAttachments: [
    {{
      attachment_id: 'att-"><img src=x onerror=alert(1)>',
      name: '"><img src=x onerror=alert(1)>.png',
      type: 'image',
      mime_type: 'image/svg+xml',
      size: 128,
      token_estimate: 512,
      truncated: true,
      truncation_reason: '<script>alert(1)</script>',
      thumbnail_data_url: 'data:image/svg+xml;base64,PHN2ZyBvbmxvYWQ9YWxlcnQoMSk+PC9zdmc+'
    }},
    {{
      name: '<script>evil()</script>.xlsx',
      type: 'file',
      size: 2048,
      estimated_tokens: 256,
      truncated: true,
      truncation_reason: '" onmouseover="alert(2)',
      thumbnail_data_url: 'javascript:alert(1)'
    }}
  ]
}};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync({json.dumps(markdown_core_js_path)}, 'utf8'), ctx);
vm.runInContext({json.dumps(funcs)} + `
  const svgOk = isSafeImageDataUrl('data:image/svg+xml;base64,PHN2Zz4=');
  const jsOk = isSafeImageDataUrl('javascript:alert(1)');
  const quoteOk = isSafeImageDataUrl('data:image/png;base64,AAAA" onerror="alert(1)');
  const pngOk = isSafeImageDataUrl('data:image/png;base64,iVBORw0KGgo=');
  const svgThumb = getAttachmentThumbnailUrl(currentChatAttachments[0]);
  const jsThumb = getAttachmentThumbnailUrl(currentChatAttachments[1]);
  renderChatAttachmentsTray();
  const msgHtml = renderAttachmentsHtml(currentChatAttachments);
  globalThis.__out = {{
    svgOk, jsOk, quoteOk, pngOk, svgThumb, jsThumb,
    trayHtml: document.getElementById('chatAttachmentsTray').innerHTML,
    msgHtml
  }};
`, ctx);
console.log(JSON.stringify(ctx.__out));
"""
        out = _run_node_harness(harness)
        self.assertFalse(out["svgOk"])
        self.assertFalse(out["jsOk"])
        self.assertFalse(out["quoteOk"])
        self.assertTrue(out["pngOk"])
        self.assertEqual(out["svgThumb"], "")
        self.assertEqual(out["jsThumb"], "")
        for html_blob in (out["trayHtml"], out["msgHtml"]):
            self.assertNotIn("<script>", html_blob)
            self.assertNotIn("<img src=x", html_blob)
            self.assertNotIn('" onerror=', html_blob)
            self.assertNotIn('" onmouseover=', html_blob)
            self.assertNotIn("javascript:alert", html_blob)
            self.assertNotIn("data:image/svg+xml", html_blob)
            self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html_blob)
            self.assertIn("&lt;script&gt;evil()&lt;/script&gt;", html_blob)

    def test_negative_control_oversized_multifile_and_base64_payloads(self):
        # 1. Frontend caps: single > 50MB, > 10 attachments, cumulative > 100MB,
        #    and session storage strips raw base64 / oversized content / unsafe thumbnails
        app_js = read_desktop_ui_js()
        funcs = "\n".join(
            _extract_js_function(app_js, fn)
            for fn in (
                "formatBytes",
                "getActiveModelContextWindow",
                "isCloudVisionModelName",
                "isVisionModelName",
                "modelSupportsVision",
                "hasVisionModelInstalled",
                "isSafeImageDataUrl",
                "sanitizeAttachmentForStorage",
                "sanitizeSessionsForStorage",
                "parseAndAddAttachment",
            )
        )
        harness = f"""
const vm = require('vm');
const toasts = [];
let fetchCalls = 0;
const ctx = {{
  console,
  toasts,
  fetchCalls,
  MAX_ATTACHMENTS_PER_MESSAGE: 10,
  MAX_SINGLE_ATTACHMENT_BYTES: 50 * 1024 * 1024,
  MAX_TOTAL_ATTACHMENT_BYTES: 100 * 1024 * 1024,
  MAX_STORED_THUMBNAIL_CHARS: 24000,
  VISION_MODEL_PATTERNS: ['gemma3', 'gemma-3', 'llava'],
  CLOUD_VISION_MODEL_PATTERNS: ['gemini-', 'gpt-4o'],
  isImageModelName() {{ return false; }},
  availableModels: [{{ name: 'gemma3:12b', supports_vision: true }}],
  activeModel: 'gemma3:12b',
  serverVisionReady: true,
  toggleInternet: {{ checked: false }},
  window: {{ __cloudProviders: [], __configuredCloudModels: [] }},
  currentChatAttachments: [],
  showToast(msg, level, title) {{ toasts.push({{ msg, level, title }}); }},
  fetch() {{ ctx.fetchCalls++; throw new Error('fetch should not be called on rejected payload'); }},
  FileReader: class {{ readAsDataURL() {{ throw new Error('FileReader should not run on rejected payload'); }} }}
}};
vm.runInNewContext({json.dumps(funcs)} + `
  (async () => {{
    // Case A: Single file > 50 MB
    await parseAndAddAttachment({{ name: 'huge.pdf', size: 51 * 1024 * 1024, type: 'application/pdf' }});
    const afterHuge = toasts.length;

    // Case B: Cumulative > 100 MB (two 45MB files already attached, adding 20MB)
    currentChatAttachments.push({{ name: 'a.bin', size: 45 * 1024 * 1024 }}, {{ name: 'b.bin', size: 45 * 1024 * 1024 }});
    await parseAndAddAttachment({{ name: 'c.bin', size: 20 * 1024 * 1024, type: 'text/plain' }});
    const afterCumulative = toasts.length;

    // Case C: > 10 attachments
    currentChatAttachments.length = 0;
    for (let i = 0; i < 10; i++) currentChatAttachments.push({{ name: 'f' + i + '.txt', size: 100 }});
    await parseAndAddAttachment({{ name: 'f11.txt', size: 100, type: 'text/plain' }});
    const afterMaxCount = toasts.length;

    // Case D: Storage sanitizer strips image_base64, oversized content, and oversized/SVG thumbs
    const sanitized = sanitizeSessionsForStorage([{{
      id: 's1',
      messages: [{{
        role: 'user',
        attachments: [{{
          attachment_id: 'att-1',
          session_id: 's1',
          name: 'big.png',
          type: 'image',
          mime_type: 'image/png',
          size: 4096,
          token_estimate: 512,
          fit_mode: 'inline',
          vault_saved: false,
          content: 'X'.repeat(50000),
          image_base64: 'A'.repeat(100000),
          thumbnail_data_url: 'data:image/png;base64,' + 'A'.repeat(30000)
        }}]
      }}]
    }}], true);

    globalThis.__out = {{
      fetchCalls,
      afterHuge,
      afterCumulative,
      afterMaxCount,
      toasts,
      sanitizedAtt: sanitized[0].messages[0].attachments[0]
    }};
    console.log(JSON.stringify(globalThis.__out));
  }})();
`, ctx);
"""
        out = _run_node_harness(harness)
        self.assertEqual(out["fetchCalls"], 0)
        self.assertEqual(out["afterHuge"], 1)
        self.assertEqual(out["afterCumulative"], 2)
        self.assertEqual(out["afterMaxCount"], 3)
        sanitized_att = out["sanitizedAtt"]
        self.assertNotIn("image_base64", sanitized_att)
        self.assertNotIn("content", sanitized_att)
        self.assertEqual(sanitized_att["thumbnail_data_url"], "")
        self.assertEqual(sanitized_att["attachment_id"], "att-1")
        self.assertEqual(sanitized_att["token_estimate"], 512)
        self.assertEqual(sanitized_att["fit_mode"], "inline")

        # 2. Backend enforces _MAX_PARSE_FILE_BODY (HTTP 413) on oversized base64 payloads
        server = ThreadingHTTPServer(("127.0.0.1", 0), bridge_server.PAIBridgeHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with mock.patch.object(bridge_server, "_MAX_PARSE_FILE_BODY", 1024):
                oversized = json.dumps(
                    {
                        "name": "huge.png",
                        "size": 4096,
                        "base64": "A" * 4096,
                    }
                ).encode("utf-8")
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/chat/parse_file",
                    data=oversized,
                    method="POST",
                    headers={
                        "Content-Type": "application/json",
                        "X-PAI-Token": bridge_server.PAI_BRIDGE_TOKEN,
                    },
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=5)
                self.assertEqual(ctx.exception.code, 413)
        finally:
            server.shutdown()
            server.server_close()

        # 3. Backend zip-bomb guard bounds decompressed .xlsx XML safely
        bomb_buf = io.BytesIO()
        with zipfile.ZipFile(bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/worksheets/sheet1.xml", "A" * (12 * 1024 * 1024))
        bomb_res = bridge_server.parse_uploaded_file_content(
            "bomb.xlsx", bomb_buf.getvalue()
        )
        self.assertIsNone(bomb_res.get("parsed_sheets"))
        self.assertLessEqual(bomb_res.get("char_count", 0), 40000)
        self.assertNotIn("A" * 100000, bomb_res.get("content", ""))

    def test_negative_control_offline_model_capability_mismatch(self):
        # 1. Backend: offline + only text-only local models (incl. gemma3:1b) + cloud key
        #    must NOT allow image attachment
        with (
            mock.patch.object(
                bridge_server,
                "get_all_installed_local_models",
                return_value=(
                    [
                        {"name": "llama3.2:3b", "supports_vision": False},
                        {"name": "gemma3:1b", "supports_vision": False},
                    ],
                    False,
                ),
            ),
            mock.patch.object(bridge_server, "is_internet_enabled", return_value=False),
            mock.patch.object(
                bridge_server,
                "list_available_cloud_models",
                return_value=[{"model": "gemini-2.5-flash", "has_key": True}],
            ),
        ):
            self.assertFalse(bridge_server.is_vision_model_installed())
            res = bridge_server.parse_uploaded_file_content(
                "offline-shot.png", _make_minimal_png(320, 240)
            )
            self.assertFalse(res["success"])
            self.assertEqual(res["code"], "VISION_MODEL_REQUIRED")

        # 2. Frontend: hasVisionModelInstalled() must return false when offline even if
        #    activeModel is a cloud vision model or serverVisionReady was cached true
        app_js = read_desktop_ui_js()
        funcs = "\n".join(
            _extract_js_function(app_js, fn)
            for fn in (
                "isCloudVisionModelName",
                "isVisionModelName",
                "modelSupportsVision",
                "hasVisionModelInstalled",
            )
        )
        harness = f"""
const vm = require('vm');
const ctx = {{
  VISION_MODEL_PATTERNS: ['gemma3', 'gemma-3', 'qwen2.5vl', 'llava', 'gemini-', 'gpt-4o'],
  CLOUD_VISION_MODEL_PATTERNS: ['gemini-', 'gpt-4o', 'claude-'],
  isImageModelName() {{ return false; }},
  availableModels: [{{ name: 'llama3.2:3b', supports_vision: false }}, {{ name: 'gemma3:1b', supports_vision: false }}],
  activeModel: 'gemini-2.5-flash',
  serverVisionReady: true,
  toggleInternet: {{ checked: false }},
  storeCloudProviders: [{{ id: 'gemini', key_count: 1, models: ['gemini-2.5-flash'] }}],
  storeConfiguredCloudModels: [],
  window: {{ __cloudProviders: [{{ id: 'gemini', key_count: 1, models: ['gemini-2.5-flash'] }}], __configuredCloudModels: [] }}
}};
ctx._lifecycleHooks = {{
  getAvailableModels: () => ctx.availableModels,
  getActiveModel: () => ctx.activeModel,
  getServerVisionReady: () => ctx.serverVisionReady,
}};
vm.runInNewContext({json.dumps(funcs)} + `
  const offlineCloudActive = hasVisionModelInstalled();
  const gemma1bVision = isVisionModelName('gemma3:1b');
  toggleInternet.checked = true;
  const onlineCloudActive = hasVisionModelInstalled();
  toggleInternet.checked = false;
  availableModels.push({{ name: 'gemma3:12b', supports_vision: true }});
  const offlineLocalVision = hasVisionModelInstalled();
  globalThis.__out = {{ offlineCloudActive, gemma1bVision, onlineCloudActive, offlineLocalVision }};
`, ctx);
console.log(JSON.stringify(ctx.__out));
"""
        out = _run_node_harness(harness)
        self.assertFalse(out["offlineCloudActive"])
        self.assertFalse(out["gemma1bVision"])
        self.assertTrue(out["onlineCloudActive"])
        self.assertTrue(out["offlineLocalVision"])

    def test_negative_control_no_accidental_prompt_or_file_egress_offline(self):
        # When internet is disabled, invoking query_cloud_ai with attached document text
        # and base64 image must fail closed with ZERO outbound HTTP or DNS calls.
        b64_png = base64.b64encode(_make_minimal_png(64, 64)).decode("ascii")
        fake_candidate = {
            "provider": "gemini",
            "model": "gemini-2.5-flash",
            "key": "dummy-key-never-sent",
            "rpm_cap": 30,
            "rpd_cap": 1000,
        }
        with (
            mock.patch.object(cloud_ai, "is_internet_enabled", return_value=False),
            mock.patch.object(
                cloud_ai, "_resolve_candidate_chain", return_value=[fake_candidate]
            ),
            mock.patch.object(
                urllib.request,
                "urlopen",
                side_effect=AssertionError(
                    "Unexpected outbound HTTP egress while offline"
                ),
            ) as mock_urlopen,
            mock.patch.object(
                socket,
                "getaddrinfo",
                side_effect=AssertionError("Unexpected DNS egress while offline"),
            ) as mock_dns,
        ):
            ok, msg = cloud_ai.query_cloud_ai(
                prompt="CONFIDENTIAL ATTACHED FILE CONTENT: Q4 Merger Draft",
                model="gemini-2.5-flash",
                images=[b64_png],
            )
        self.assertFalse(ok)
        self.assertIn("offline", msg.lower())
        mock_urlopen.assert_not_called()
        mock_dns.assert_not_called()


if __name__ == "__main__":
    unittest.main()
