import base64
import io
import json
import struct
import sys
import unittest
import zipfile
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
if str(_REPO_ROOT / "desktop") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "desktop"))
if str(_REPO_ROOT / "research") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "research"))

import bridge_server  # noqa: E402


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
            bridge_server,
            "_extract_pdf_text_structured",
            return_value="Structured PDF Content Page 1",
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
            bridge_server, "_extract_pdf_text_structured", return_value=None
        ):
            res_fb = bridge_server.parse_uploaded_file_content("fallback.pdf", raw_pdf)
        self.assertTrue(res_fb["success"])
        self.assertIn("Fallback PDF Text", res_fb["content"])

    def test_cloud_ai_call_sites_forward_images_parameter(self):
        src = (_REPO_ROOT / "desktop" / "bridge_server.py").read_text(encoding="utf-8")
        # Verify all 4 chat-path query_cloud_ai call sites forward images=images_for_ollama
        self.assertGreaterEqual(src.count("images=images_for_ollama or None"), 4)


if __name__ == "__main__":
    unittest.main()
