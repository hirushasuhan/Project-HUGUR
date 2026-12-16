"""Closed-Loop Autonomous Computer-Use Verifier, Zoom ROI & DPI Calibration (Phase 3 / Plan 02).

Eliminates blind desktop click loops (`MAX_STEPS=10` fire-and-forget) with:
  1. `CredentialGuard` (`T47`): refuses unattended Vision screenshots & pauses before password managers / `.env`.
  2. `needs_visual_grounding()`: detects Chromium/Electron/Canvas/Game windows where UIA reports >=3 wrapper panes.
  3. `screenshot_to_screen_coords()` & `capture_zoom_roi()`: DPI-normalized full-to-virtual coordinate transform
     plus 1:1 cropped region zoom (`desktop_zoom`) for disambiguating small UI targets.
  4. `ActionDeltaVerifier` & `StuckPivotController`: pre/post UIA hash + perceptual ROI dHash diffing to force
     strategy pivots (`uia -> zoom_vision -> keyboard_nav -> playwright_dom`) and halt after 3 stalls.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
from dataclasses import asdict, dataclass
from typing import Any, Dict, Optional, Tuple

_CREDENTIAL_WINDOW_RE = re.compile(
    r"(?:1password|bitwarden|keepass|lastpass|dashlane|keeper\s*vault|"
    r"\.env\b|id_rsa\b|credentials\.json|cloud_ai\.json|wallet\s*seed|private\s*key)",
    re.IGNORECASE,
)

_VISUAL_CANVAS_PROC_RE = re.compile(
    r"(?:chrome|msedge|brave|firefox|electron|code|cursor|godot|unity|unreal|pygame|sdl2|obs64|blender|figma)",
    re.IGNORECASE,
)


class CredentialGuard:
    """Fails closed before photographing or automating credential-bearing windows (`T47`)."""

    @staticmethod
    def is_sensitive_window(title: str = "", process: str = "") -> bool:
        combined = f"{title or ''} {process or ''}".strip()
        return bool(combined and _CREDENTIAL_WINDOW_RE.search(combined))


def needs_visual_grounding(
    state: Dict[str, Any],
    *,
    recent_stall_count: int = 0,
) -> bool:
    """Triggers Vision even when UIA reports wrapper nodes inside Electron/Canvas/WebView windows."""
    elements = state.get("elements") or []
    fg = state.get("foreground") or {}
    proc = str(fg.get("process") or "")
    title = str(fg.get("title") or "")
    if recent_stall_count >= 1:
        return True
    if len(elements) < 8:
        return True
    if _VISUAL_CANVAS_PROC_RE.search(proc) or _VISUAL_CANVAS_PROC_RE.search(title):
        return True
    return False


def screenshot_to_screen_coords(
    px: int,
    py: int,
    shot_meta: Dict[str, Any],
    screen_meta: Optional[Dict[str, Any]] = None,
) -> Tuple[int, int]:
    """Maps normalized screenshot pixels deterministically into Windows virtual screen coords."""
    cap_w = max(1, int(shot_meta.get("width") or 1280))
    cap_h = max(1, int(shot_meta.get("height") or 720))
    orig_w = max(
        1, int(shot_meta.get("orig_width") or (screen_meta or {}).get("width") or cap_w)
    )
    orig_h = max(
        1,
        int(shot_meta.get("orig_height") or (screen_meta or {}).get("height") or cap_h),
    )
    left = int((screen_meta or {}).get("left", shot_meta.get("left", 0)) or 0)
    top = int((screen_meta or {}).get("top", shot_meta.get("top", 0)) or 0)

    sx = left + round(float(px) * (orig_w / cap_w))
    sy = top + round(float(py) * (orig_h / cap_h))
    sx = max(-3840, min(7680, sx))
    sy = max(-2160, min(4320, sy))
    return sx, sy


def compute_uia_fingerprint(state: Dict[str, Any]) -> str:
    """Stable SHA-256 hash of foreground metadata + compact UIA control identities."""
    fg = state.get("foreground") or {}
    elems = state.get("elements") or []
    compact = {
        "title": str(fg.get("title") or "")[:120],
        "proc": str(fg.get("process") or "")[:64],
        "elems": [
            (
                str(e.get("type") or ""),
                str(e.get("name") or "")[:40],
                int(e.get("cx") or 0),
                int(e.get("cy") or 0),
            )
            for e in elems[:60]
        ],
    }
    raw = json.dumps(compact, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def compute_roi_dhash(image_b64: str) -> str:
    """Computes a compact 64-bit gradient difference hash (or deterministic byte hash fallback)."""
    if not image_b64:
        return ""
    try:
        raw = base64.b64decode(image_b64, validate=False)
    except Exception:
        return ""
    try:
        from PIL import Image  # type: ignore

        img = Image.open(io.BytesIO(raw)).convert("L").resize((9, 8))
        px = list(img.getdata())
        bits = 0
        idx = 0
        for row in range(8):
            row_start = row * 9
            for col in range(8):
                if px[row_start + col] > px[row_start + col + 1]:
                    bits |= 1 << idx
                idx += 1
        return f"{bits:016x}"
    except Exception:
        return hashlib.sha256(raw).hexdigest()[:16]


def dhash_hamming_distance(h1: str, h2: str) -> int:
    if not h1 or not h2:
        return 0
    try:
        v = int(h1, 16) ^ int(h2, 16)
        return v.bit_count()
    except ValueError:
        return 0 if h1 == h2 else 16


def crop_zoom_from_screenshot(
    shot_meta: Dict[str, Any],
    center_x: int,
    center_y: int,
    box_w: int = 360,
    box_h: int = 240,
) -> Dict[str, Any]:
    """Crops a lossless 1:1 ROI window from screenshot bytes for zoomed small-target inspection."""
    b64 = str(shot_meta.get("base64") or "")
    if not b64:
        return {"ok": False, "error": "No base64 screenshot payload available to zoom."}
    try:
        raw = base64.b64decode(b64, validate=False)
        from PIL import Image  # type: ignore

        img = Image.open(io.BytesIO(raw))
        iw, ih = img.size
        cap_w = max(1, int(shot_meta.get("width") or iw))
        cap_h = max(1, int(shot_meta.get("height") or ih))
        orig_w = max(1, int(shot_meta.get("orig_width") or cap_w))
        orig_h = max(1, int(shot_meta.get("orig_height") or cap_h))

        cx_img = int(round(center_x * (iw / orig_w)))
        cy_img = int(round(center_y * (ih / orig_h)))
        bw = max(80, min(640, int(box_w)))
        bh = max(60, min(480, int(box_h)))
        x1 = max(0, cx_img - bw // 2)
        y1 = max(0, cy_img - bh // 2)
        x2 = min(iw, x1 + bw)
        y2 = min(ih, y1 + bh)
        cropped = img.crop((x1, y1, x2, y2))
        buf = io.BytesIO()
        cropped.save(buf, format="PNG")
        return {
            "ok": True,
            "base64": base64.b64encode(buf.getvalue()).decode("ascii"),
            "roi_bounds": {"left": x1, "top": y1, "width": x2 - x1, "height": y2 - y1},
            "center_screen": [center_x, center_y],
        }
    except Exception as exc:
        return {"ok": False, "error": f"Zoom crop unavailable: {exc}"}


@dataclass
class ActionVerificationResult:
    action_kind: str
    pre_uia_hash: str
    post_uia_hash: str
    pre_roi_dhash: str = ""
    post_roi_dhash: str = ""
    uia_changed: bool = False
    visual_delta_bits: int = 0
    focus_window_changed: bool = False
    delta_confirmed: bool = False
    recommended_pivot: str = "none"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class ActionDeltaVerifier:
    """Verifies whether each dispatched desktop action actually changed screen/UIA state."""

    @staticmethod
    def verify_action_delta(
        action_kind: str,
        pre_state: Dict[str, Any],
        post_state: Dict[str, Any],
        *,
        pre_dhash: str = "",
        post_dhash: str = "",
    ) -> ActionVerificationResult:
        pre_u = compute_uia_fingerprint(pre_state)
        post_u = compute_uia_fingerprint(post_state)
        pre_fg = (pre_state.get("foreground") or {}).get("title", "")
        post_fg = (post_state.get("foreground") or {}).get("title", "")
        focus_changed = str(pre_fg) != str(post_fg)
        uia_changed = pre_u != post_u
        vis_bits = dhash_hamming_distance(pre_dhash, post_dhash)
        confirmed = bool(
            uia_changed
            or focus_changed
            or vis_bits >= 4
            or action_kind in ("wait", "zoom", "done")
        )
        return ActionVerificationResult(
            action_kind=action_kind,
            pre_uia_hash=pre_u,
            post_uia_hash=post_u,
            pre_roi_dhash=pre_dhash,
            post_roi_dhash=post_dhash,
            uia_changed=uia_changed,
            visual_delta_bits=vis_bits,
            focus_window_changed=focus_changed,
            delta_confirmed=confirmed,
            recommended_pivot="none" if confirmed else "zoom_vision",
        )


class StuckPivotController:
    """Tracks unverified coordinate/action stalls and escalates strategy pivots cleanly."""

    PIVOT_SEQUENCE = ("uia", "zoom_vision", "keyboard_nav", "playwright_dom")

    def __init__(self, max_stalls: int = 3) -> None:
        self.max_stalls = max(2, int(max_stalls))
        self.stall_count: int = 0
        self.same_target_stalls: Dict[str, int] = {}
        self.current_strategy_idx: int = 0

    def record(self, target_key: str, delta_confirmed: bool) -> Tuple[str, bool]:
        """Returns `(next_strategy, should_abort)` after an action verification step."""
        if delta_confirmed:
            self.stall_count = 0
            self.same_target_stalls.clear()
            return self.PIVOT_SEQUENCE[self.current_strategy_idx], False

        self.stall_count += 1
        self.same_target_stalls[target_key] = (
            self.same_target_stalls.get(target_key, 0) + 1
        )
        if (
            self.stall_count >= self.max_stalls
            or self.same_target_stalls[target_key] >= self.max_stalls
        ):
            return "abort_stall", True

        # Advance grounding/execution strategy cleanly on stall
        self.current_strategy_idx = min(
            len(self.PIVOT_SEQUENCE) - 1, self.current_strategy_idx + 1
        )
        return self.PIVOT_SEQUENCE[self.current_strategy_idx], False
