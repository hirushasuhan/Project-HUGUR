# ruff: noqa: E402
"""Native file/folder dialogs, uploaded document parsing, image prompt heuristics, and local STT/TTS."""

from __future__ import annotations

import base64
import json
import math
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

from .lazy import (
    _MAX_DECOMPRESSED_ARCHIVE_BYTES,
    _VAULT_IMAGE_EXTENSIONS,
    _attachment_vault_mod,
    _vault_parse_document_full,
    _vault_verify_mime,
    no_window_kwargs,
    platform_ops,
)
from .logging_store import _log
from .models_ollama import is_vision_model_installed
from .stt_installer import install_status, installed_python


def _get_or_compile_windows_folder_picker() -> str | None:
    """Return precompiled Win32 GUI folder picker binary (FINDING-14: no on-demand csc.exe compilation)."""
    if sys.platform != "win32":
        return None

    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates = [
        os.path.join(base_dir, "bin", "pai_folder_picker.exe"),
        os.path.join(base_dir, "..", "desktop", "bin", "pai_folder_picker.exe"),
    ]
    for c in candidates:
        if os.path.isfile(c) and os.path.getsize(c) > 0:
            return os.path.normpath(c)
    return None


def open_native_file_dialog(
    title: str = "Select GGUF Model File",
    initial_path: str = "",
    file_filter: str = "GGUF Models (*.gguf)|*.gguf|All Files (*.*)|*.*",
) -> str | None:
    """Open native OS file picker dialog (OpenFileDialog on Windows, zenity/kdialog on Linux) for .gguf files."""
    if sys.platform == "win32":
        try:
            temp_dir = tempfile.gettempdir()
            out_txt = os.path.join(
                temp_dir, f"pai_picked_file_{os.getpid()}_{int(time.time() * 1000)}.txt"
            )
            ps1_file = os.path.join(
                temp_dir, f"pai_file_picker_{os.getpid()}_{int(time.time() * 1000)}.ps1"
            )
            ps_code = """param([string]$dlgTitle, [string]$targetOut, [string]$initPath, [string]$flt)
Add-Type -AssemblyName System.Windows.Forms
$top = New-Object System.Windows.Forms.Form
$top.TopMost = $true
$top.WindowState = [System.Windows.Forms.FormWindowState]::Minimized
$top.Show()
$top.Activate()
$f = New-Object System.Windows.Forms.OpenFileDialog
$f.Title = if ($dlgTitle) { $dlgTitle } else { "Select GGUF Model File" }
$f.Filter = if ($flt) { $flt } else { "GGUF Models (*.gguf)|*.gguf|All Files (*.*)|*.*" }
$f.Multiselect = $false
if ($initPath -and [System.IO.Directory]::Exists($initPath)) {
    $f.InitialDirectory = $initPath
} elseif ($initPath -and [System.IO.File]::Exists($initPath)) {
    $f.InitialDirectory = [System.IO.Path]::GetDirectoryName($initPath)
}
$res = $f.ShowDialog($top)
$top.Dispose()
if ($res -eq [System.Windows.Forms.DialogResult]::OK -and $f.FileName) {
    [System.IO.File]::WriteAllText($targetOut, $f.FileName, (New-Object System.Text.UTF8Encoding($false)))
    exit 0
} else {
    exit 2
}
"""
            with open(ps1_file, "w", encoding="utf-8") as f:
                f.write(ps_code)
            cmd = [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                ps1_file,
                title,
                out_txt,
                initial_path or "",
                file_filter,
            ]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=300.0,
                **no_window_kwargs(),
                check=False,
            )
            try:
                if os.path.isfile(ps1_file):
                    os.remove(ps1_file)
            except Exception:
                _log.debug(
                    "open_native_file_dialog failed to remove temp ps1_file",
                    exc_info=True,
                )
            if proc.returncode == 0 and os.path.isfile(out_txt):
                selected = Path(out_txt).read_text(encoding="utf-8-sig").strip()
                try:
                    os.remove(out_txt)
                except Exception:
                    _log.debug(
                        "open_native_file_dialog failed to remove temp out_txt",
                        exc_info=True,
                    )
                if selected and os.path.isfile(selected):
                    return os.path.normpath(selected)
        except Exception:
            _log.debug(
                "open_native_file_dialog win32 suppressed exception", exc_info=True
            )
        return None

    # Linux / POSIX fallback via zenity or kdialog if available
    for tool_cmd in (
        [
            "zenity",
            "--file-selection",
            f"--title={title}",
            "--file-filter=GGUF Models (*.gguf) | *.gguf",
            "--file-filter=All files | *",
        ],
        [
            "kdialog",
            "--getopenfilename",
            initial_path or str(Path.home()),
            "*.gguf|GGUF Models",
        ],
    ):
        if shutil.which(tool_cmd[0]):
            try:
                proc = subprocess.run(
                    tool_cmd, capture_output=True, text=True, timeout=120.0, check=False
                )
                if proc.returncode == 0:
                    selected = (proc.stdout or "").strip()
                    if selected and os.path.isfile(selected):
                        return os.path.normpath(selected)
            except Exception:
                _log.debug("open_native_file_dialog posix picker failed", exc_info=True)
            break
    return None


def open_native_folder_dialog(
    title: str = "Select Project Workspace Folder", initial_path: str = ""
) -> str | None:
    """Open native OS folder picker dialog via desktop.platform_ops and return selected path (or None)."""
    res = platform_ops.open_native_folder_dialog(
        title=title,
        initial_path=initial_path,
        picker_exe_resolver=_get_or_compile_windows_folder_picker,
    )
    return res.path


_DEFAULT_OPEN_NATIVE_FOLDER_DIALOG = open_native_folder_dialog


def _open_native_folder_dialog_result(
    title: str = "Select Project Workspace Folder",
    initial_path: str = "",
) -> platform_ops.FolderDialogResult:
    """Return structured FolderDialogResult while preserving compatibility with tests that patch open_native_folder_dialog."""
    if open_native_folder_dialog is _DEFAULT_OPEN_NATIVE_FOLDER_DIALOG:
        return platform_ops.open_native_folder_dialog(
            title=title,
            initial_path=initial_path,
            picker_exe_resolver=_get_or_compile_windows_folder_picker,
        )
    picked = open_native_folder_dialog(title=title, initial_path=initial_path)
    if isinstance(picked, platform_ops.FolderDialogResult):
        return picked
    if picked:
        return platform_ops.FolderDialogResult(path=str(picked))
    return platform_ops.FolderDialogResult(cancelled=True)


def _extract_image_dimensions(raw_bytes: bytes, ext: str) -> tuple[int, int] | None:
    """Best-effort pure-Python header parser for PNG/JPEG/GIF/BMP/WebP dimensions."""

    try:
        if len(raw_bytes) >= 24 and raw_bytes[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", raw_bytes[16:24])
            if w > 0 and h > 0:
                return int(w), int(h)
        if len(raw_bytes) >= 10 and raw_bytes[:6] in (b"GIF87a", b"GIF89a"):
            w, h = struct.unpack("<HH", raw_bytes[6:10])
            if w > 0 and h > 0:
                return int(w), int(h)
        if len(raw_bytes) >= 26 and raw_bytes[:2] == b"BM":
            w, h = struct.unpack("<ii", raw_bytes[18:26])
            if w > 0 and abs(h) > 0:
                return int(w), abs(int(h))
        if (
            len(raw_bytes) >= 30
            and raw_bytes[:4] == b"RIFF"
            and raw_bytes[8:12] == b"WEBP"
        ):
            chunk = raw_bytes[12:16]
            if chunk == b"VP8X" and len(raw_bytes) >= 30:
                w = 1 + int.from_bytes(raw_bytes[24:27], "little")
                h = 1 + int.from_bytes(raw_bytes[27:30], "little")
                return w, h
            if chunk == b"VP8 " and len(raw_bytes) >= 30:
                w, h = struct.unpack("<HH", raw_bytes[26:30])
                return w & 0x3FFF, h & 0x3FFF
        if len(raw_bytes) >= 4 and raw_bytes[:2] == b"\xff\xd8":
            idx = 2
            n = len(raw_bytes)
            while idx + 4 <= n:
                if raw_bytes[idx] != 0xFF:
                    idx += 1
                    continue
                marker = raw_bytes[idx + 1]
                idx += 2
                if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                    continue
                if idx + 2 > n:
                    break
                seg_len = struct.unpack(">H", raw_bytes[idx : idx + 2])[0]
                if marker in (
                    0xC0,
                    0xC1,
                    0xC2,
                    0xC3,
                    0xC5,
                    0xC6,
                    0xC7,
                    0xC9,
                    0xCA,
                    0xCB,
                    0xCD,
                    0xCE,
                    0xCF,
                ):
                    if idx + 7 <= n:
                        h, w = struct.unpack(">HH", raw_bytes[idx + 3 : idx + 7])
                        if w > 0 and h > 0:
                            return int(w), int(h)
                    break
                if seg_len < 2:
                    break
                idx += seg_len
    except Exception:
        _log.debug(
            "_extract_image_dimensions: failed to parse %s header", ext, exc_info=True
        )
    return None


def _estimate_image_tokens(raw_bytes: bytes, ext: str) -> int:
    """Estimate vision token budget based on image dimensions (tile-based approximation)."""
    dims = _extract_image_dimensions(raw_bytes, ext)
    if not dims:
        # Fallback scaled modestly by file size (256..1024 tokens)
        kb = max(1, len(raw_bytes) // 1024)
        return max(256, min(1024, 256 + kb // 2))
    w, h = dims
    tiles_w = max(1, (w + 511) // 512)
    tiles_h = max(1, (h + 511) // 512)
    tiles = min(16, tiles_w * tiles_h)
    return 85 + tiles * 170


def _estimate_text_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


_BRIDGE_MAX_XLSX_SHEETS = 3


def parse_uploaded_file_content(
    filename: str,
    raw_bytes: bytes,
    max_chars: int | None = None,
) -> dict[str, Any]:
    """Extract readable text from txt, md, pdf, docx, xlsx, csv, images, and code files."""
    import os

    ext = os.path.splitext(filename)[1].lower().lstrip(".")
    text = ""
    truncated = False
    truncation_reasons: list[str] = []
    total_sheets: int | None = None
    parsed_sheets: int | None = None
    page_count = 0

    try:
        # 1. Image Files (.png, .jpg, .jpeg, .webp, .gif, .bmp) for Multimodal Vision
        if ext in _VAULT_IMAGE_EXTENSIONS:
            if not is_vision_model_installed():
                return {
                    "success": False,
                    "filename": filename,
                    "error": (
                        "Image attachment disabled: No Vision Model is currently available. "
                        "Install a local vision model (e.g. gemma3:12b, qwen2.5vl, llama3.2-vision, llava) "
                        "or configure a cloud vision API key before attaching images."
                    ),
                    "code": "VISION_MODEL_REQUIRED",
                }
            try:
                _ext_v, verified_mime = _vault_verify_mime(filename, raw_bytes)
            except _attachment_vault_mod.VaultSecurityError as exc:
                return {
                    "success": False,
                    "filename": filename,
                    "error": str(exc),
                    "code": "INVALID_MIME",
                }
            b64_img = base64.b64encode(raw_bytes).decode("ascii")
            est_tokens = _estimate_image_tokens(raw_bytes, ext)
            return {
                "success": True,
                "filename": filename,
                "type": "image",
                "mime_type": verified_mime,
                "size": len(raw_bytes),
                "char_count": len(b64_img),
                "estimated_tokens": est_tokens,
                "token_estimate": est_tokens,
                "truncated": False,
                "truncation_reason": "",
                "total_sheets": None,
                "parsed_sheets": None,
                "sheet_count": 0,
                "page_count": 0,
                "fit_mode": "inline",
                "recommended_fit_mode": "inline",
                "exceeds_window": False,
                "vault_saved": False,
                "content": f"[ATTACHED IMAGE: {filename} (Multimodal visual data)]",
                "image_base64": b64_img,
                "preview": f"[Attached Image: {filename} - {round(len(raw_bytes) / 1024, 1)} KB]",
            }

        # 2. All document formats delegate to desktop.attachment_vault.parse_document_full
        parsed = _vault_parse_document_full(
            filename,
            raw_bytes,
            max_decomp_bytes=_MAX_DECOMPRESSED_ARCHIVE_BYTES,
            max_sheets=_BRIDGE_MAX_XLSX_SHEETS if ext in ("xlsx", "xls") else None,
        )
        text = parsed["text"]
        page_count = int(parsed.get("page_count") or 0)
        total_sheets = parsed.get("total_sheets")
        parsed_sheets = parsed.get("parsed_sheets")
        if (
            total_sheets is not None
            and parsed_sheets is not None
            and total_sheets > parsed_sheets
        ):
            truncated = True
            truncation_reasons.append(
                f"Parsed {parsed_sheets} of {total_sheets} sheets (limit: {_BRIDGE_MAX_XLSX_SHEETS})"
            )
    except _attachment_vault_mod.VaultSecurityError as e:
        return {"success": False, "error": str(e)}
    except Exception as e:
        return {"success": False, "error": f"Failed to parse {filename}: {e}"}

    raw_clean = text.strip()
    if max_chars is not None and int(max_chars) > 0:
        char_limit = max(1000, int(max_chars))
        if len(raw_clean) > char_limit:
            truncated = True
            truncation_reasons.append(
                f"Text truncated to {char_limit:,} of {len(raw_clean):,} characters"
            )
        clean_text = raw_clean[:char_limit]
    else:
        clean_text = raw_clean
    est_tokens = _estimate_text_tokens(clean_text)
    return {
        "success": True,
        "filename": filename,
        "type": ext,
        "mime_type": "text/plain",
        "size": len(raw_bytes),
        "char_count": len(clean_text),
        "estimated_tokens": est_tokens,
        "token_estimate": est_tokens,
        "truncated": truncated,
        "truncation_reason": "; ".join(truncation_reasons),
        "total_sheets": total_sheets,
        "parsed_sheets": parsed_sheets,
        "sheet_count": int(total_sheets or 0),
        "page_count": int(page_count or 0),
        "fit_mode": "inline",
        "recommended_fit_mode": "inline",
        "exceeds_window": False,
        "vault_saved": False,
        "content": clean_text,
        "preview": clean_text[:200] + ("..." if len(clean_text) > 200 else ""),
    }


_IMAGE_NON_VISUAL_EXCLUSION_RE = re.compile(
    r"\b(?:website|web\s*app|webapp|html|css|javascript|typescript|react|next\.?js|vue|python|code|script|"
    r"api|endpoint|server|sql|database|unit\s*test|pytest|bug|error|traceback|function|class\s+|algorithm|"
    r"form|dropdown|select|button|submit|input\s*field|survey|questionnaire|checklist|schedule|timeline|"
    r"chart|bar\s*chart|line\s*chart|pie\s*chart|graph|table|dashboard|report|forecast|weather|analysis|analyze|"
    r"compare|comparison|summary|plan|guide|tutorial|openui|interactive|workflow|calculator|tracker|"
    r"how\s+to\b|how\s+do\b|what\s+is\b|why\s+does\b|explain\b|summarize\b|translate\b|essay|email|article)\b",
    re.IGNORECASE,
)

_IMAGE_VISUAL_NOUN_RE = re.compile(
    r"\b(?:image|img|picture|pic|photo|photograph|illustration|painting|portrait|wallpaper|logo|poster|"
    r"avatar|banner|thumbnail|icon|cartoon|anime|artwork|sketch|scene|pinthura|pinthurayak|chithra|chithrayak)\b",
    re.IGNORECASE,
)

_IMAGE_ADVISORY_RE = re.compile(
    r"\b(?:suggest\w*|sugget\w*|idea\w*|prompt\w*|recommend\w*|option\w*|choices?|example\w*|monawada|kiyanna)\b",
    re.IGNORECASE,
)

_IMAGE_ACTION_VERB_RE = re.compile(
    r"^\s*(?:(?:please|can\s+you|could\s+you|would\s+you|kindly|mata|poddak|mata\s+poddak)\s+)*"
    r"(?:generate|genarate|generat|genrate|create|draw|paint|sketch|render|illustrate|design|make)\s+"
    r"(?:(?:an?|the|me|for\s+me)\s+)*(.+)$",
    re.IGNORECASE,
)


def _extract_natural_image_prompt(prompt_text: str) -> str | None:
    """Detects natural-language image synthesis requests (with or without `/image`, even with typos like `genarate`)."""
    raw = (prompt_text or "").strip()
    if not raw:
        return None
    low = raw.lower()
    if low.startswith(("/image ", "/img ", "/image\n", "/img\n")) or low in (
        "/image",
        "/img",
    ):
        return re.sub(r"^/(?:image|img)\s*", "", raw, flags=re.IGNORECASE).strip()

    # Negative control: asking for image suggestions, ideas, or prompt recommendations is NEVER direct synthesis
    if _IMAGE_ADVISORY_RE.search(low):
        return None

    # Negative control: coding/website/documentation questions are NEVER intercepted
    if _IMAGE_NON_VISUAL_EXCLUSION_RE.search(low) and not re.search(
        r"\b(?:generate|genarate|draw|paint|sketch|render|create)\s+(?:an?\s+)?(?:image|picture|photo|illustration|portrait|logo|wallpaper|poster|artwork)\b",
        low,
    ):
        return None
    if low.startswith(("who ", "what ", "why ", "when ", "where ", "which ", "how ")):
        return None

    # Pattern 1: Singlish visual requests ("sunset beach ekaka photo ekak hadanna", "mata ... pinthurayak andanna")
    if _IMAGE_VISUAL_NOUN_RE.search(low) and re.search(
        r"\b(?:hadanna|hadala|andanna|adanna|draw|paint|generate|genarate|generat|create|make|render|design)\b",
        low,
    ):
        cleaned = re.sub(
            r"(?i)^(?:please|can\s+you|could\s+you|mata|poddak)\s+",
            "",
            raw,
        ).strip()
        cleaned = re.sub(
            r"(?i)\b(?:generate|genarate|generat|create|draw|paint|render|make)\s+(?:an?\s+)?(?:image|picture|pic|photo|illustration|artwork|wallpaper|logo|poster)\s*(?::|\b(?:of|for|about|with)\b)?\s*",
            "",
            cleaned,
        ).strip()
        cleaned = re.sub(
            r"(?i)\b(?:ekaka|ekak|hadala\s+denna|hadanna|andanna|adanna|pinthurayak|chithrayak|photo\s+ekak|image\s+ekak)\b",
            "",
            cleaned,
        ).strip()
        return cleaned or raw

    # Pattern 2: Direct action phrasing like "can you genarate sunset beach" or "draw cyberpunk cityscape"
    m = _IMAGE_ACTION_VERB_RE.match(raw)
    if m and not low.endswith("?"):
        subject = (m.group(1) or "").strip()
        if subject and len(subject.split()) <= 24:
            subject = re.sub(
                r"(?i)^(?:an?\s+)?(?:image|picture|pic|photo|illustration|painting|sketch|artwork)\s+(?:of|showing|with|about)?\s*",
                "",
                subject,
            ).strip()
            if subject and not _IMAGE_NON_VISUAL_EXCLUSION_RE.search(subject):
                return subject
    return None


def _extract_llm_image_action_json(reply_text: str) -> str | None:
    """Recovers `{ "action": "generate_image", "prompt": "..." }` JSON accidentally emitted by text models."""
    txt = str(reply_text or "").strip()
    if '"generate_image"' not in txt and "'generate_image'" not in txt:
        return None
    m = re.search(
        r"\{[\s\S]*?\"action\"\s*:\s*\"generate_image\"[\s\S]*?\"prompt\"\s*:\s*\"([^\"]{3,500})\"[\s\S]*?\}",
        txt,
    )
    if m:
        return m.group(1).strip()
    return None


def _looks_like_image_generation_request(prompt_text: str) -> bool:
    """Distinguishes visual image-generation requests from general text/coding/Q&A questions when an image model is selected."""
    txt = (prompt_text or "").strip().lower()
    if not txt:
        return False
    if txt.startswith(("/image", "/img")):
        return True
    if _extract_natural_image_prompt(prompt_text) is not None:
        return True
    has_visual = bool(_IMAGE_VISUAL_NOUN_RE.search(txt)) or any(
        re.search(rf"\b{tok}\b", txt)
        for tok in (
            "draw",
            "paint",
            "sketch",
            "illustrate",
            "render",
            "genarate",
            "generate",
        )
    )
    if has_visual and not _IMAGE_NON_VISUAL_EXCLUSION_RE.search(txt):
        return True
    chat_question_starts = (
        "who ",
        "what ",
        "why ",
        "when ",
        "where ",
        "which ",
        "how ",
        "can you explain",
        "can you write ",
        "write a ",
        "write python",
        "write code",
        "fix ",
        "debug ",
        "help me ",
        "tell me ",
        "translate ",
        "summarize ",
        "compare ",
        "list ",
        "hi",
        "hello",
        "hey",
        "good morning",
        "good evening",
        "ayubowan",
        "kohomada",
    )
    if txt.endswith("?") or txt.startswith(chat_question_starts):
        return False
    if any(
        w in txt
        for w in (
            "kiyanna",
            "mokakda",
            "kawda",
            "code",
            "script",
            "error",
            "bug",
            "function",
            "class ",
        )
    ):
        return False
    return True


# Local-First Offline Audio (STT Dictation & TTS Read Aloud)
# ==============================================================================

_MAX_AUDIO_DECODED_BYTES = 12 * 1024 * 1024  # 12 MiB decoded audio upload cap
_MAX_TTS_TEXT_CHARS = 10000
_VALID_STT_MODEL_SIZES = (
    "tiny",
    "tiny.en",
    "base",
    "base.en",
    "small",
    "small.en",
    "medium",
    "medium.en",
)
_STT_MODEL_FALLBACKS = {
    "tiny": "tiny.en",
    "base": "base.en",
    "small": "small.en",
    "medium": "medium.en",
}


def _hf_hub_cache_dirs() -> list[Path]:
    dirs: list[Path] = []
    hub_env = os.environ.get("HF_HUB_CACHE", "").strip()
    if hub_env:
        dirs.append(Path(hub_env))
    hf_home = os.environ.get("HF_HOME", "").strip()
    if hf_home:
        dirs.append(Path(hf_home) / "hub")
    dirs.append(Path.home() / ".cache" / "huggingface" / "hub")
    unique: list[Path] = []
    seen: set[str] = set()
    for d in dirs:
        key = str(d)
        if key not in seen:
            seen.add(key)
            unique.append(d)
    return unique


def _detect_cached_whisper_models() -> list[str]:
    """Return valid faster-whisper model names whose snapshot contains a non-empty model.bin."""
    cached: list[str] = []
    for cache_dir in _hf_hub_cache_dirs():
        if not cache_dir.is_dir():
            continue
        for model_name in _VALID_STT_MODEL_SIZES:
            if model_name in cached:
                continue
            repo_dir = cache_dir / f"models--Systran--faster-whisper-{model_name}"
            snaps_dir = repo_dir / "snapshots"
            if not snaps_dir.is_dir():
                continue
            for model_bin in snaps_dir.glob("*/model.bin"):
                try:
                    if model_bin.is_file() and model_bin.stat().st_size > 1024 * 1024:
                        cached.append(model_name)
                        break
                except OSError:
                    continue
    return cached


def _resolve_cached_whisper_model(preferred: str, cached: list[str]) -> str:
    """Resolve a requested Whisper size to a locally cached model (e.g. base -> base.en)."""
    norm = str(preferred or "base").strip().lower()
    if norm not in _VALID_STT_MODEL_SIZES:
        norm = "base"
    if norm in cached:
        return norm
    alt = _STT_MODEL_FALLBACKS.get(norm)
    if alt and alt in cached:
        return alt
    if "base" in cached:
        return "base"
    if "base.en" in cached:
        return "base.en"
    if cached:
        return cached[0]
    return norm


_AUDIO_MIME_TO_EXT = {
    "audio/webm": ".webm",
    "audio/ogg": ".ogg",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/mp4": ".m4a",
    "audio/mpeg": ".mp3",
    "audio/flac": ".flac",
}
_FASTER_WHISPER_MODELS: dict[str, Any] = {}
_FASTER_WHISPER_LOCK = threading.Lock()


def _strip_markdown_for_speech(text: str) -> str:
    """Strip Markdown syntax and fenced code blocks so TTS reads natural prose."""
    if not text:
        return ""
    cleaned = str(text)
    # Remove <think>...</think> reasoning blocks if present
    cleaned = re.sub(r"<think>[\s\S]*?</think>", " ", cleaned, flags=re.IGNORECASE)
    # Remove fenced code blocks (```...``` and ~~~...~~~)
    cleaned = re.sub(r"```[\s\S]*?```", " code block omitted. ", cleaned)
    cleaned = re.sub(r"~~~[\s\S]*?~~~", " code block omitted. ", cleaned)
    # Remove HTML tags
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    # Convert Markdown images ![alt](url) -> alt
    cleaned = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", cleaned)
    # Convert Markdown links [label](url) -> label
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", cleaned)
    # Remove bare URLs
    cleaned = re.sub(r"https?://\S+", "", cleaned)
    # Strip inline code backticks while keeping the identifier
    cleaned = re.sub(r"`([^`]+)`", r"\1", cleaned)
    # Strip Markdown table separator rows
    cleaned = re.sub(r"(?m)^\s*\|?[\s:-]+\|[\s|:-]*$", " ", cleaned)
    # Replace table pipes with commas for natural pauses
    cleaned = cleaned.replace("|", ", ")
    # Strip headings, blockquotes, list bullets, and horizontal rules
    cleaned = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", cleaned)
    cleaned = re.sub(r"(?m)^\s*>\s?", "", cleaned)
    cleaned = re.sub(r"(?m)^\s*([-*_]){3,}\s*$", " ", cleaned)
    cleaned = re.sub(r"(?m)^\s*[-*+]\s+", "", cleaned)
    cleaned = re.sub(r"(?m)^\s*\d+\.\s+", "", cleaned)
    # Strip emphasis / strikethrough markers without mangling snake_case identifiers
    cleaned = re.sub(r"(\*\*|__|~~)", "", cleaned)
    cleaned = re.sub(r"(?<!\w)[*_]+|[*_]+(?!\w)", "", cleaned)
    cleaned = cleaned.replace("*", "")
    # Collapse excessive whitespace
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _module_available(module_name: str) -> bool:
    try:
        import importlib.util

        return importlib.util.find_spec(module_name) is not None
    except Exception:
        return False


def _detect_local_audio_capabilities() -> dict[str, Any]:
    """Probe local offline STT and TTS runtimes without making any network calls."""
    stt_engines: list[str] = []
    if _module_available("faster_whisper") or installed_python() is not None:
        stt_engines.append("faster-whisper")
    whisper_cpp_model = os.environ.get("HUGUR_WHISPER_CPP_MODEL", "").strip()
    has_whisper_cpp_model = bool(
        whisper_cpp_model and os.path.isfile(whisper_cpp_model)
    )
    for bin_name in ("whisper-cli", "whisper-cpp", "whisper"):
        if not shutil.which(bin_name):
            continue
        if bin_name in ("whisper-cli", "whisper-cpp") and not has_whisper_cpp_model:
            continue
        stt_engines.append(bin_name)
        break

    tts_engines: list[str] = []
    tts_voices: list[dict[str, str]] = []
    piper_bin = shutil.which("piper")
    piper_model = os.environ.get("HUGUR_PIPER_MODEL", "").strip()
    piper_model_valid = bool(piper_model and os.path.isfile(piper_model))
    piper_installed = bool(piper_bin or _module_available("piper"))
    piper_needs_model = False
    piper_note = ""
    if piper_bin and piper_model_valid:
        tts_engines.append("piper")
        tts_voices.append({"id": "piper:default", "label": "Piper (Local Neural)"})
    elif piper_installed:
        piper_needs_model = True
        piper_note = (
            "Piper is installed without a local voice model file. "
            "Configure a local Piper .onnx model file to enable Piper synthesis."
        )

    sys_name = platform.system().lower()
    if sys_name == "windows":
        if shutil.which("powershell") or shutil.which("powershell.exe"):
            tts_engines.append("windows-sapi")
            tts_voices.append(
                {"id": "system:default", "label": "Windows System Speech (Offline)"}
            )
    elif sys_name == "linux":
        if shutil.which("espeak-ng"):
            tts_engines.append("espeak-ng")
            tts_voices.append(
                {"id": "system:default", "label": "espeak-ng (Offline System)"}
            )
        elif shutil.which("espeak"):
            tts_engines.append("espeak")
            tts_voices.append(
                {"id": "system:default", "label": "espeak (Offline System)"}
            )
        elif shutil.which("pico2wave"):
            tts_engines.append("pico2wave")
            tts_voices.append(
                {"id": "system:default", "label": "pico2wave (Offline System)"}
            )
    elif sys_name == "darwin":
        if shutil.which("say"):
            tts_engines.append("macos-say")
            tts_voices.append(
                {"id": "system:default", "label": "macOS Speech (Offline System)"}
            )

    if not tts_voices:
        tts_voices.append(
            {"id": "system:default", "label": "System Default (Not Installed)"}
        )

    stt_setup = (
        "Install local offline STT with: pip install faster-whisper "
        "(pre-cached locally), install the OpenAI whisper CLI, or place "
        "whisper-cli / whisper-cpp on PATH and set HUGUR_WHISPER_CPP_MODEL "
        "to a local GGML/GGUF model file."
    )
    tts_setup = (
        "Install local neural TTS with piper on PATH (pip install piper-tts) "
        "and set HUGUR_PIPER_MODEL to a local .onnx voice model file, "
        "or install espeak-ng on Linux. Windows uses built-in System.Speech offline."
    )

    cached_whisper = _detect_cached_whisper_models()
    default_stt_model = _resolve_cached_whisper_model("base", cached_whisper)
    return {
        "success": True,
        "local_only": True,
        "stt": {
            "available": len(stt_engines) > 0,
            "engine": stt_engines[0] if stt_engines else None,
            "engines": stt_engines,
            "models": list(_VALID_STT_MODEL_SIZES),
            "cached_models": cached_whisper,
            "default_model": default_stt_model,
            "setup_instructions": "" if stt_engines else stt_setup,
            "install": install_status(),
        },
        "tts": {
            "available": len(tts_engines) > 0,
            "engine": tts_engines[0] if tts_engines else None,
            "engines": tts_engines,
            "voices": tts_voices,
            "default_voice": tts_voices[0]["id"],
            "speeds": [0.75, 1.0, 1.25, 1.5, 2.0],
            "setup_instructions": "" if tts_engines else tts_setup,
            "piper_needs_model": piper_needs_model,
            "piper_note": piper_note,
        },
    }


def _transcribe_isolated_whisper(
    isolated_python: Path, audio_path: str, model_name: str, language: str | None
) -> tuple[int, dict[str, Any]]:
    worker = Path(__file__).with_name("stt_worker.py")
    env = dict(os.environ)
    env["HF_HUB_OFFLINE"] = "1"
    env["TRANSFORMERS_OFFLINE"] = "1"
    proc = subprocess.run(
        [
            str(isolated_python),
            "-I",
            str(worker),
            audio_path,
            model_name,
            language or "",
        ],
        check=False,
        **no_window_kwargs(
            {
                "capture_output": True,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "env": env,
                "timeout": 120,
            }
        ),
    )
    if proc.returncode != 0:
        err_tail = " ".join((proc.stderr or "").splitlines()[-2:]).strip()[:200]
        if err_tail:
            _log.debug(
                "Isolated faster-whisper worker failed for '%s': %s",
                model_name,
                err_tail,
            )
        return 503, {
            "success": False,
            "error_code": "stt_model_not_cached",
            "error": f"Local Whisper model '{model_name}' is not cached offline or could not start.",
            "setup_instructions": "Cache a Whisper model locally before dictation.",
        }
    try:
        result = json.loads(proc.stdout)
    except (TypeError, ValueError):
        return 500, {
            "success": False,
            "error": "Dictation runtime returned an unreadable result.",
        }
    return 200, {
        "success": True,
        "text": str(result.get("text") or ""),
        "engine": "faster-whisper",
        "model": model_name,
        "language": str(result.get("language") or ""),
    }


def _transcribe_local_audio(
    audio_bytes: bytes,
    mime_type: str = "audio/webm",
    model_size: str = "base",
    language: str = "",
) -> tuple[int, dict[str, Any]]:
    """Transcribe local audio bytes strictly offline using faster-whisper or whisper-cli."""
    if not audio_bytes:
        return 400, {
            "success": False,
            "error_code": "stt_empty_audio",
            "error": "Audio payload is empty.",
        }
    if len(audio_bytes) > _MAX_AUDIO_DECODED_BYTES:
        return 413, {
            "success": False,
            "error_code": "stt_payload_too_large",
            "error": f"Audio payload exceeds maximum allowed size ({_MAX_AUDIO_DECODED_BYTES // (1024 * 1024)} MiB).",
        }

    norm_model = str(model_size or "base").strip().lower()
    if norm_model not in _VALID_STT_MODEL_SIZES:
        norm_model = "base"

    base_mime = str(mime_type or "audio/webm").split(";", 1)[0].strip().lower()
    suffix = _AUDIO_MIME_TO_EXT.get(base_mime, ".webm")
    norm_lang = re.sub(r"[^a-zA-Z-]", "", str(language or "").strip())[:16] or None

    caps = _detect_local_audio_capabilities()
    if "faster-whisper" in caps["stt"]["engines"]:
        norm_model = _resolve_cached_whisper_model(
            norm_model, list(caps["stt"].get("cached_models") or [])
        )
    if not caps["stt"]["available"]:
        return 503, {
            "success": False,
            "error_code": "stt_runtime_missing",
            "error": "No local speech-to-text runtime is installed.",
            "setup_instructions": caps["stt"]["setup_instructions"],
        }

    tmp_path = None
    tmp_out_dir = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix="hugur_stt_", suffix=suffix, delete=False
        ) as tmp_file:
            tmp_file.write(audio_bytes)
            tmp_path = tmp_file.name

        if "faster-whisper" in caps["stt"]["engines"]:
            isolated_python = installed_python()
            if not _module_available("faster_whisper") and isolated_python is not None:
                return _transcribe_isolated_whisper(
                    isolated_python, tmp_path, norm_model, norm_lang
                )
            from faster_whisper import WhisperModel  # type: ignore

            with _FASTER_WHISPER_LOCK:
                model = _FASTER_WHISPER_MODELS.get(norm_model)
                if model is None:
                    # Strictly local_files_only=True so Local-Only air-gap mode
                    # never issues outbound network calls during transcription.
                    try:
                        model = WhisperModel(
                            norm_model,
                            device="cpu",
                            compute_type="int8",
                            local_files_only=True,
                        )
                    except Exception:
                        _log.debug(
                            "Local faster-whisper model '%s' failed to load offline",
                            norm_model,
                            exc_info=True,
                        )
                        return 503, {
                            "success": False,
                            "error_code": "stt_model_not_cached",
                            "error": f"Local Whisper model '{norm_model}' is not cached offline.",
                            "model": norm_model,
                            "setup_instructions": (
                                f"Pre-download the '{norm_model}' Whisper model into your local "
                                "cache before running in Local-Only mode."
                            ),
                        }
                    _FASTER_WHISPER_MODELS[norm_model] = model

            segments, info = model.transcribe(
                tmp_path,
                language=norm_lang,
                vad_filter=True,
            )
            transcript = " ".join(
                str(seg.text or "").strip() for seg in segments
            ).strip()
            return 200, {
                "success": True,
                "text": transcript,
                "engine": "faster-whisper",
                "model": norm_model,
                "language": getattr(info, "language", norm_lang or ""),
            }

        # Fallback to local whisper-cli / whisper-cpp / OpenAI whisper binary if runnable
        whisper_cpp_model = os.environ.get("HUGUR_WHISPER_CPP_MODEL", "").strip()
        has_whisper_cpp_model = bool(
            whisper_cpp_model and os.path.isfile(whisper_cpp_model)
        )
        cli_bin = next(
            (
                b
                for b in ("whisper-cli", "whisper-cpp", "whisper")
                if shutil.which(b)
                and (b not in ("whisper-cli", "whisper-cpp") or has_whisper_cpp_model)
            ),
            None,
        )
        if cli_bin in ("whisper-cli", "whisper-cpp"):
            cmd = [
                cli_bin,
                "-m",
                whisper_cpp_model,
                "-f",
                tmp_path,
                "--no-timestamps",
            ]
            if norm_lang:
                cmd.extend(["-l", norm_lang])
            proc = subprocess.run(
                cmd,
                check=False,
                **no_window_kwargs(
                    {
                        "capture_output": True,
                        "text": True,
                        "encoding": "utf-8",
                        "errors": "replace",
                        "timeout": 60,
                    }
                ),
            )
            if proc.returncode != 0:
                err_msg = (proc.stderr or proc.stdout or "Transcription failed").strip()
                _log.debug(
                    "Local STT binary '%s' exited with %d: %s",
                    cli_bin,
                    proc.returncode,
                    err_msg[:300],
                )
                return 500, {
                    "success": False,
                    "error_code": "stt_binary_failed",
                    "error": "Local speech-to-text engine failed to transcribe this recording.",
                    "setup_instructions": caps["stt"]["setup_instructions"],
                }
            return 200, {
                "success": True,
                "text": (proc.stdout or "").strip(),
                "engine": cli_bin,
                "model": norm_model,
            }

        if cli_bin == "whisper":
            tmp_out_dir = tempfile.mkdtemp(prefix="hugur_stt_out_")
            cmd = [
                cli_bin,
                tmp_path,
                "--model",
                norm_model,
                "--output_format",
                "txt",
                "--output_dir",
                tmp_out_dir,
            ]
            if norm_lang:
                cmd.extend(["--language", norm_lang])
            proc = subprocess.run(
                cmd,
                check=False,
                **no_window_kwargs(
                    {
                        "capture_output": True,
                        "text": True,
                        "encoding": "utf-8",
                        "errors": "replace",
                        "timeout": 60,
                    }
                ),
            )
            if proc.returncode != 0:
                err_msg = (proc.stderr or proc.stdout or "Transcription failed").strip()
                return 500, {
                    "success": False,
                    "error": f"Local STT binary failed: {err_msg[:300]}",
                    "setup_instructions": caps["stt"]["setup_instructions"],
                }
            out_dir_path = Path(tmp_out_dir)
            txt_path: Path | None = out_dir_path / f"{Path(tmp_path).stem}.txt"
            if txt_path is None or not txt_path.is_file():
                txt_path = next(out_dir_path.glob("*.txt"), None)
            if txt_path is not None and txt_path.is_file():
                transcript = txt_path.read_text(
                    encoding="utf-8", errors="replace"
                ).strip()
            else:
                transcript = (proc.stdout or "").strip()
            return 200, {
                "success": True,
                "text": transcript,
                "engine": cli_bin,
                "model": norm_model,
            }

        return 503, {
            "success": False,
            "error_code": "stt_runtime_missing",
            "error": "No local speech-to-text runtime is available.",
            "setup_instructions": caps["stt"]["setup_instructions"],
        }
    except subprocess.TimeoutExpired:
        return 504, {
            "success": False,
            "error_code": "stt_timeout",
            "error": "Local audio transcription timed out.",
        }
    except Exception:
        _log.debug("Local audio transcription failed unexpectedly", exc_info=True)
        return 500, {
            "success": False,
            "error_code": "stt_transcription_failed",
            "error": "Local audio transcription failed unexpectedly.",
        }
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        if tmp_out_dir:
            try:
                shutil.rmtree(tmp_out_dir, ignore_errors=True)
            except OSError:
                pass


def _synthesize_local_speech(
    text: str,
    voice: str = "system:default",
    speed: float = 1.0,
) -> tuple[int, bytes | None, dict[str, Any]]:
    """Synthesize speech WAV bytes strictly offline via piper or OS-native TTS."""
    raw_text = str(text or "")
    if len(raw_text) > _MAX_TTS_TEXT_CHARS:
        return (
            400,
            None,
            {
                "success": False,
                "error": f"Text exceeds maximum read-aloud length ({_MAX_TTS_TEXT_CHARS} characters).",
            },
        )

    spoken_text = _strip_markdown_for_speech(raw_text)
    if not spoken_text:
        return (
            400,
            None,
            {
                "success": False,
                "error": "No speakable text remained after stripping Markdown and code blocks.",
            },
        )

    try:
        norm_speed = float(speed)
        if not math.isfinite(norm_speed):
            norm_speed = 1.0
    except (TypeError, ValueError):
        norm_speed = 1.0
    norm_speed = max(0.5, min(2.5, norm_speed))
    norm_voice = str(voice or "system:default").strip()[:120]

    caps = _detect_local_audio_capabilities()
    if not caps["tts"]["available"]:
        return (
            503,
            None,
            {
                "success": False,
                "error": "No local text-to-speech runtime is installed.",
                "setup_instructions": caps["tts"]["setup_instructions"],
            },
        )

    tmp_wav = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix="hugur_tts_", suffix=".wav", delete=False
        ) as wf:
            tmp_wav = wf.name

        # 1. Piper CLI if installed and requested (or preferred when configured via HUGUR_PIPER_MODEL)
        piper_bin = shutil.which("piper")
        piper_model = os.environ.get("HUGUR_PIPER_MODEL", "").strip()
        if (
            piper_bin
            and piper_model
            and os.path.isfile(piper_model)
            and (norm_voice.startswith("piper:") or norm_voice == "system:default")
        ):
            length_scale = f"{max(0.4, min(2.0, 1.0 / norm_speed)):.2f}"
            proc = subprocess.run(
                [
                    piper_bin,
                    "--model",
                    piper_model,
                    "--output_file",
                    tmp_wav,
                    "--length_scale",
                    length_scale,
                ],
                check=False,
                **no_window_kwargs(
                    {
                        "input": spoken_text.encode("utf-8"),
                        "capture_output": True,
                        "timeout": 45,
                    }
                ),
            )
            if proc.returncode == 0 and os.path.getsize(tmp_wav) > 44:
                return 200, Path(tmp_wav).read_bytes(), {"engine": "piper"}

        # 2. OS-native offline TTS fallback (Windows System.Speech / Linux espeak-ng/espeak/pico2wave / macOS say)
        sys_name = platform.system().lower()
        if sys_name == "windows":
            ps_exe = shutil.which("powershell.exe") or shutil.which("powershell")
            if ps_exe:
                # Map speed (0.5..2.5) to SAPI Rate (-10..10, 0 = 1.0x)
                sapi_rate = max(-10, min(10, int(round((norm_speed - 1.0) * 6))))
                ps_script = (
                    "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
                    "Add-Type -AssemblyName System.Speech; "
                    "$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                    f"$synth.Rate = {sapi_rate}; "
                    "$text = [Console]::In.ReadToEnd(); "
                    "$synth.SetOutputToWaveFile($env:HUGUR_TTS_OUT_WAV); "
                    "$synth.Speak($text); "
                    "$synth.Dispose();"
                )
                env = os.environ.copy()
                env["HUGUR_TTS_OUT_WAV"] = tmp_wav
                proc = subprocess.run(
                    [ps_exe, "-NoProfile", "-NonInteractive", "-Command", ps_script],
                    check=False,
                    **no_window_kwargs(
                        {
                            "input": spoken_text.encode("utf-8"),
                            "capture_output": True,
                            "timeout": 45,
                            "env": env,
                        }
                    ),
                )
                if proc.returncode == 0 and os.path.getsize(tmp_wav) > 44:
                    return 200, Path(tmp_wav).read_bytes(), {"engine": "windows-sapi"}

        elif sys_name == "linux":
            espeak_bin = shutil.which("espeak-ng") or shutil.which("espeak")
            if espeak_bin:
                wpm = str(max(80, min(420, int(round(170 * norm_speed)))))
                proc = subprocess.run(
                    [espeak_bin, "-s", wpm, "-w", tmp_wav, "--stdin"],
                    input=spoken_text.encode("utf-8"),
                    capture_output=True,
                    timeout=45,
                    check=False,
                )
                if proc.returncode == 0 and os.path.getsize(tmp_wav) > 44:
                    return (
                        200,
                        Path(tmp_wav).read_bytes(),
                        {"engine": os.path.basename(espeak_bin)},
                    )
            pico_bin = shutil.which("pico2wave")
            if pico_bin:
                proc = subprocess.run(
                    [pico_bin, "-w", tmp_wav, "--", spoken_text],
                    capture_output=True,
                    timeout=45,
                    check=False,
                )
                if proc.returncode == 0 and os.path.getsize(tmp_wav) > 44:
                    return 200, Path(tmp_wav).read_bytes(), {"engine": "pico2wave"}

        elif sys_name == "darwin":
            say_bin = shutil.which("say")
            if say_bin:
                rate_wpm = str(max(90, min(420, int(round(180 * norm_speed)))))
                proc = subprocess.run(
                    [
                        say_bin,
                        "-r",
                        rate_wpm,
                        "-o",
                        tmp_wav,
                        "--data-format=LEI16@22050",
                    ],
                    input=spoken_text.encode("utf-8"),
                    capture_output=True,
                    timeout=45,
                    check=False,
                )
                if proc.returncode == 0 and os.path.getsize(tmp_wav) > 44:
                    return 200, Path(tmp_wav).read_bytes(), {"engine": "macos-say"}

        return (
            503,
            None,
            {
                "success": False,
                "error": "Local text-to-speech synthesis failed to produce audio.",
                "setup_instructions": caps["tts"]["setup_instructions"],
            },
        )
    except subprocess.TimeoutExpired:
        return (
            504,
            None,
            {"success": False, "error": "Local speech synthesis timed out."},
        )
    except Exception as exc:
        return (
            500,
            None,
            {"success": False, "error": f"Local speech synthesis error: {exc}"},
        )
    finally:
        if tmp_wav:
            try:
                os.unlink(tmp_wav)
            except OSError:
                pass
