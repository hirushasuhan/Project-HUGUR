"""Internal image submodule for research.cloud_ai."""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from research._cloud_ai_pkg.config import get_provider_key, load_cloud_config
from research._cloud_ai_pkg.egress import (
    _OFFLINE_MODE_ERROR,
    USER_AGENT,
    _endpoint_matches_canonical_provider,
    _guarded_urlopen,
    _is_gemini_endpoint,
    _is_openai_image_endpoint,
    _resolve_provider_endpoint,
    _validate_cloud_endpoint_url,
)
from research.net_guard import (
    SENSITIVE_REDIRECT_HEADERS as _SENSITIVE_REDIRECT_HEADERS,  # noqa: F401
)
from research.net_guard import (
    NoRedirect as _NoRedirect,  # noqa: F401
)
from research.net_guard import (
    _get_blocked_bridge_port,  # noqa: F401
)
from research.net_guard import (
    read_bounded as _read_bounded,
)

_log = logging.getLogger(__name__)

try:
    from research.internet_service import is_internet_enabled
except ImportError:

    def is_internet_enabled() -> bool:
        flag = os.environ.get("PAI_INTERNET_ENABLED", "1").strip().lower()
        return flag not in ("0", "false", "no", "off")


# -----------------------------------------------------------------------------
# Image Generation Bridge (Imagen 3, DALL-E, Local fallback)
# -----------------------------------------------------------------------------
def generate_image_cloud(
    prompt: str,
    model: str | None = None,
    provider_url: str | None = None,
    api_key: str | None = None,
) -> tuple[bool, str, str | None, str | None]:
    """Generate image using Gemini Imagen, OpenAI DALL-E, or local high-res fallback."""
    prompt_clean = prompt.strip()
    if not prompt_clean:
        return False, "Prompt cannot be empty for image generation.", None, None

    online = is_internet_enabled()

    images_dir = Path.home() / ".pai" / "generated_images"
    images_dir.mkdir(parents=True, exist_ok=True)
    filename = f"pai_image_{int(time.time())}.png"
    out_file = images_dir / filename
    backend_errors: list[str] = []

    def _sanitize_err_msg(err_obj: Any) -> str:
        msg = re.sub(r"\s+", " ", str(err_obj or "")).strip()
        msg = re.sub(
            r"(?:[A-Za-z]:)?(?:\\\\|/)?(?:Users|home)(?:\\\\|/)[^\\\\/\s]+",
            "<user>",
            msg,
        )
        return msg[:180]

    def _decode_and_reencode_image_b64(raw_b64: Any) -> tuple[bytes, str]:
        if not isinstance(raw_b64, str):
            raise ValueError("Image base64 payload must be a string")
        cleaned = re.sub(r"[ \t\r\n]+", "", raw_b64)
        if not cleaned:
            raise ValueError("Empty image base64 payload")
        img_bytes = base64.b64decode(cleaned, validate=True)
        if img_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        elif img_bytes.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
        elif (
            len(img_bytes) >= 12
            and img_bytes.startswith(b"RIFF")
            and img_bytes[8:12] == b"WEBP"
        ):
            mime = "image/webp"
        else:
            raise ValueError(
                "Decoded payload does not match PNG, JPEG, or WebP magic bytes"
            )
        canonical_b64 = base64.b64encode(img_bytes).decode("ascii")
        return img_bytes, f"data:{mime};base64,{canonical_b64}"

    if online:
        cfg = load_cloud_config()
        target_model = model or "imagen-3.0-generate-002"
        key = api_key
        endpoint = provider_url

        for cm in cfg.get("configured_models", []):
            if cm.get("model_name") == target_model:
                key = key or cm.get("api_key")
                endpoint = endpoint or cm.get("provider_url")
                break

        if not key:
            if "imagen" in target_model.lower() or "gemini" in target_model.lower():
                if not endpoint or _endpoint_matches_canonical_provider(
                    endpoint, "gemini"
                ):
                    key = get_provider_key("gemini")
                    endpoint = (
                        endpoint or "https://generativelanguage.googleapis.com/v1beta"
                    )
            elif "dall-e" in target_model.lower() or "openai" in target_model.lower():
                if not endpoint or _endpoint_matches_canonical_provider(
                    endpoint, "openai"
                ):
                    key = get_provider_key("openai")
                    endpoint = (
                        endpoint or "https://api.openai.com/v1/images/generations"
                    )

        # Never send a text/chat Gemini model name (e.g. gemini-3.8-flash) to :predict
        imagen_model = (
            target_model
            if "imagen" in target_model.lower()
            else "imagen-3.0-generate-002"
        )

        # 1. Try Gemini Imagen
        if key and endpoint and _is_gemini_endpoint(endpoint):
            try:
                safe_model = urllib.parse.quote(imagen_model, safe="")
                target_url = f"https://generativelanguage.googleapis.com/v1beta/models/{safe_model}:predict"
                payload: dict[str, Any] = {
                    "instances": [{"prompt": prompt_clean}],
                    "parameters": {
                        "sampleCount": 1,
                        "aspectRatio": "1:1",
                        "outputMimeType": "image/png",
                    },
                }
                req = urllib.request.Request(
                    target_url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "User-Agent": USER_AGENT,
                        "x-goog-api-key": key,
                    },
                    method="POST",
                )
                with _guarded_urlopen(req, timeout=60.0, allow_private=False) as resp:
                    raw_resp, truncated = _read_bounded(resp, 16 * 1024 * 1024)
                    if not truncated:
                        data = json.loads(raw_resp.decode("utf-8"))
                        preds = data.get("predictions", [])
                        if preds and "bytesBase64Encoded" in preds[0]:
                            img_bytes, data_uri = _decode_and_reencode_image_b64(
                                preds[0]["bytesBase64Encoded"]
                            )
                            out_file.write_bytes(img_bytes)
                            return True, data_uri, str(out_file), filename
            except Exception as exc:
                backend_errors.append(f"Gemini Imagen: {_sanitize_err_msg(exc)}")

        # 2. Try OpenAI DALL-E
        if key and endpoint and _is_openai_image_endpoint(endpoint):
            try:
                target_url = (
                    endpoint
                    if endpoint.endswith("/images/generations")
                    else f"{endpoint.rstrip('/')}/images/generations"
                )
                target_url = _validate_cloud_endpoint_url(
                    target_url, allow_private=False
                )
                payload = {
                    "model": target_model if "dall-e" in target_model else "dall-e-3",
                    "prompt": prompt_clean,
                    "n": 1,
                    "size": "1024x1024",
                    "response_format": "b64_json",
                }
                req = urllib.request.Request(
                    target_url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {key}",
                        "User-Agent": USER_AGENT,
                    },
                    method="POST",
                )
                with _guarded_urlopen(req, timeout=60.0, allow_private=False) as resp:
                    raw_resp, truncated = _read_bounded(resp, 16 * 1024 * 1024)
                    if truncated:
                        raise ValueError("Image API response exceeded size limit")
                    data = json.loads(raw_resp.decode("utf-8"))
                    items = data.get("data", [])
                    if items:
                        first = items[0]
                        if "b64_json" in first:
                            img_bytes, data_uri = _decode_and_reencode_image_b64(
                                first["b64_json"]
                            )
                            out_file.write_bytes(img_bytes)
                            return True, data_uri, str(out_file), filename
                        elif "url" in first:
                            img_url = str(first["url"]).strip()
                            with _guarded_urlopen(
                                img_url, timeout=30.0, allow_private=False
                            ) as img_resp:
                                img_bytes, img_truncated = _read_bounded(
                                    img_resp, 16 * 1024 * 1024
                                )
                                if img_truncated:
                                    raise ValueError(
                                        "Downloaded image exceeded size limit"
                                    )
                                out_file.write_bytes(img_bytes)
                                b64_data = base64.b64encode(img_bytes).decode("ascii")
                                data_uri = f"data:image/png;base64,{b64_data}"
                                return True, data_uri, str(out_file), filename
            except Exception as exc:
                backend_errors.append(f"OpenAI DALL-E: {_sanitize_err_msg(exc)}")

        # 3. Free Hugging Face Inference API (if huggingface key configured)
        hf_key = get_provider_key("huggingface")
        if hf_key and (target_model in ("hf-flux-schnell", "flux-schnell") or not key):
            try:
                hf_url = _validate_cloud_endpoint_url(
                    "https://router.huggingface.co/hf-inference/models/black-forest-labs/FLUX.1-schnell",
                    allow_private=False,
                )
                hf_req = urllib.request.Request(
                    hf_url,
                    data=json.dumps({"inputs": prompt_clean}).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {hf_key}",
                        "User-Agent": USER_AGENT,
                    },
                    method="POST",
                )
                with _guarded_urlopen(
                    hf_req, timeout=60.0, allow_private=False
                ) as hf_resp:
                    img_bytes, truncated = _read_bounded(hf_resp, 16 * 1024 * 1024)
                    if not truncated and (
                        img_bytes.startswith(b"\x89PNG\r\n\x1a\n")
                        or img_bytes.startswith(b"\xff\xd8\xff")
                    ):
                        out_file.write_bytes(img_bytes)
                        b64_data = base64.b64encode(img_bytes).decode("ascii")
                        mime = (
                            "image/png"
                            if img_bytes.startswith(b"\x89PNG")
                            else "image/jpeg"
                        )
                        return (
                            True,
                            f"data:{mime};base64,{b64_data}",
                            str(out_file),
                            filename,
                        )
            except Exception as exc:
                backend_errors.append(f"HuggingFace: {_sanitize_err_msg(exc)}")

        # 4. Cloudflare Workers AI Free Tier (@cf/black-forest-labs/flux-1-schnell)
        cf_key = get_provider_key("cloudflare")
        cf_img_ep, cf_img_err = _resolve_provider_endpoint(
            "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/@cf/black-forest-labs/flux-1-schnell",
            provider="cloudflare",
        )
        if cf_key and not cf_img_err:
            try:
                cf_url = _validate_cloud_endpoint_url(
                    cf_img_ep,
                    allow_private=False,
                )
                cf_req = urllib.request.Request(
                    cf_url,
                    data=json.dumps({"prompt": prompt_clean, "steps": 4}).encode(
                        "utf-8"
                    ),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {cf_key}",
                        "User-Agent": USER_AGENT,
                    },
                    method="POST",
                )
                with _guarded_urlopen(
                    cf_req, timeout=60.0, allow_private=False
                ) as cf_resp:
                    raw_cf, cf_trunc = _read_bounded(cf_resp, 16 * 1024 * 1024)
                    if not cf_trunc:
                        if raw_cf.startswith(b"\x89PNG\r\n\x1a\n") or raw_cf.startswith(
                            b"\xff\xd8\xff"
                        ):
                            out_file.write_bytes(raw_cf)
                            b64_data = base64.b64encode(raw_cf).decode("ascii")
                            return (
                                True,
                                f"data:image/png;base64,{b64_data}",
                                str(out_file),
                                filename,
                            )
                        cf_json = json.loads(raw_cf.decode("utf-8", errors="replace"))
                        b64_cf = (cf_json.get("result") or {}).get("image")
                        if b64_cf:
                            img_bytes, data_uri = _decode_and_reencode_image_b64(b64_cf)
                            out_file.write_bytes(img_bytes)
                            return True, data_uri, str(out_file), filename
            except Exception as exc:
                backend_errors.append(f"Cloudflare: {_sanitize_err_msg(exc)}")

        # 5. Free Keyless Pollinations FLUX + AI Horde fallback (Online Only, net_guard SSRF validated)
        keyless_allowed = is_internet_enabled()
        if keyless_allowed:
            try:
                encoded_prompt = urllib.parse.quote(prompt_clean[:500], safe="")
                pol_url = f"https://image.pollinations.ai/prompt/{encoded_prompt}?model=flux&width=768&height=768&nologo=true"
                pol_req = urllib.request.Request(
                    pol_url,
                    headers={
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PAI-Desktop/1.5"
                    },
                    method="GET",
                )
                with _guarded_urlopen(
                    pol_req, timeout=50.0, allow_private=False
                ) as pol_resp:
                    img_bytes, pol_trunc = _read_bounded(pol_resp, 16 * 1024 * 1024)
                    if not pol_trunc and (
                        img_bytes.startswith(b"\x89PNG\r\n\x1a\n")
                        or img_bytes.startswith(b"\xff\xd8\xff")
                        or (
                            img_bytes.startswith(b"RIFF") and img_bytes[8:12] == b"WEBP"
                        )
                    ):
                        out_file.write_bytes(img_bytes)
                        b64_data = base64.b64encode(img_bytes).decode("ascii")
                        mime = (
                            "image/png"
                            if img_bytes.startswith(b"\x89PNG")
                            else (
                                "image/webp"
                                if img_bytes.startswith(b"RIFF")
                                else "image/jpeg"
                            )
                        )
                        return (
                            True,
                            f"data:{mime};base64,{b64_data}",
                            str(out_file),
                            filename,
                        )
                    backend_errors.append("Pollinations returned a non-image payload")
            except urllib.error.HTTPError as he:
                retry_after = ""
                try:
                    retry_after = (
                        str(he.headers.get("Retry-After") or "").strip()
                        if he.headers
                        else ""
                    )
                except Exception as read_exc:
                    _log.debug("Failed reading image HTTP error body: %s", read_exc)
                if he.code in (402, 429):
                    wait_hint = (
                        f" (wait ~{retry_after}s)"
                        if retry_after
                        else " (1 free image per ~45s cooldown)"
                    )
                    backend_errors.append(f"Pollinations free tier cooldown{wait_hint}")
                else:
                    backend_errors.append(f"Pollinations HTTP {he.code}")
            except Exception as exc:
                backend_errors.append(f"Pollinations: {_sanitize_err_msg(exc)}")

            # 5b. Secondary Free Keyless Cluster Fallback: AI Horde Anonymous API (no card or signup needed)
            if is_internet_enabled():
                try:
                    horde_submit_url = _validate_cloud_endpoint_url(
                        "https://stablehorde.net/api/v2/generate/async",
                        allow_private=False,
                    )
                    horde_payload = json.dumps(
                        {
                            "prompt": prompt_clean[:500],
                            "params": {
                                "width": 512,
                                "height": 512,
                                "steps": 16,
                                "n": 1,
                            },
                            "nsfw": False,
                            "models": [
                                "FLUX.1-schnell",
                                "Deliberate",
                                "AlbedoBase XL (SDXL)",
                            ],
                        }
                    ).encode("utf-8")
                    horde_req = urllib.request.Request(
                        horde_submit_url,
                        data=horde_payload,
                        headers={
                            "Content-Type": "application/json",
                            "apikey": "0000000000",
                            "Client-Agent": "PAI-Desktop:1.5:github",
                        },
                        method="POST",
                    )
                    with _guarded_urlopen(
                        horde_req, timeout=15.0, allow_private=False
                    ) as h_resp:
                        raw_h, _ = _read_bounded(h_resp, 256 * 1024)
                        h_data = json.loads(raw_h.decode("utf-8", errors="replace"))
                        job_id = str(h_data.get("id") or "").strip()
                    if job_id and re.fullmatch(r"[a-zA-Z0-9-]{8,64}", job_id):
                        check_url = _validate_cloud_endpoint_url(
                            f"https://stablehorde.net/api/v2/generate/check/{job_id}",
                            allow_private=False,
                        )
                        status_url = _validate_cloud_endpoint_url(
                            f"https://stablehorde.net/api/v2/generate/status/{job_id}",
                            allow_private=False,
                        )
                        poll_deadline = time.time() + 45.0
                        is_done = False
                        while time.time() < poll_deadline and is_internet_enabled():
                            time.sleep(3.0)
                            chk_req = urllib.request.Request(
                                check_url,
                                headers={"Client-Agent": "PAI-Desktop:1.5:github"},
                                method="GET",
                            )
                            with _guarded_urlopen(
                                chk_req, timeout=10.0, allow_private=False
                            ) as c_resp:
                                raw_c, _ = _read_bounded(c_resp, 128 * 1024)
                                c_data = json.loads(
                                    raw_c.decode("utf-8", errors="replace")
                                )
                                if c_data.get("done") or not c_data.get(
                                    "is_possible", True
                                ):
                                    is_done = bool(c_data.get("done"))
                                    break
                        if is_done and is_internet_enabled():
                            st_req = urllib.request.Request(
                                status_url,
                                headers={"Client-Agent": "PAI-Desktop:1.5:github"},
                                method="GET",
                            )
                            with _guarded_urlopen(
                                st_req, timeout=15.0, allow_private=False
                            ) as s_resp:
                                raw_s, _ = _read_bounded(s_resp, 1024 * 1024)
                                s_data = json.loads(
                                    raw_s.decode("utf-8", errors="replace")
                                )
                                gens = s_data.get("generations") or []
                                if gens and gens[0].get("img"):
                                    img_ref = str(gens[0]["img"]).strip()
                                    if img_ref.startswith(("https://", "http://")):
                                        img_dl_req = urllib.request.Request(
                                            img_ref,
                                            headers={"User-Agent": USER_AGENT},
                                            method="GET",
                                        )
                                        with _guarded_urlopen(
                                            img_dl_req,
                                            timeout=25.0,
                                            allow_private=False,
                                        ) as img_r:
                                            img_bytes, img_trunc = _read_bounded(
                                                img_r, 16 * 1024 * 1024
                                            )
                                    else:
                                        img_bytes, data_uri = (
                                            _decode_and_reencode_image_b64(img_ref)
                                        )
                                        out_file.write_bytes(img_bytes)
                                        return True, data_uri, str(out_file), filename
                                    if not img_trunc and (
                                        img_bytes.startswith(b"\x89PNG\r\n\x1a\n")
                                        or img_bytes.startswith(b"\xff\xd8\xff")
                                        or (
                                            img_bytes.startswith(b"RIFF")
                                            and img_bytes[8:12] == b"WEBP"
                                        )
                                    ):
                                        out_file.write_bytes(img_bytes)
                                        b64_data = base64.b64encode(img_bytes).decode(
                                            "ascii"
                                        )
                                        mime = (
                                            "image/png"
                                            if img_bytes.startswith(b"\x89PNG")
                                            else (
                                                "image/webp"
                                                if img_bytes.startswith(b"RIFF")
                                                else "image/jpeg"
                                            )
                                        )
                                        return (
                                            True,
                                            f"data:{mime};base64,{b64_data}",
                                            str(out_file),
                                            filename,
                                        )
                        backend_errors.append(
                            "AI Horde free cluster timed out waiting for worker"
                        )
                except Exception as exc:
                    backend_errors.append(f"AI Horde: {_sanitize_err_msg(exc)}")

    # 6. Local diffusion loopback fallback (stable-diffusion.cpp server / A1111 / Forge on :7860)
    for local_ep in (
        "http://127.0.0.1:7860/sdapi/v1/txt2img",
        "http://localhost:7860/sdapi/v1/txt2img",
    ):
        try:
            sd_payload = json.dumps(
                {"prompt": prompt_clean, "steps": 20, "width": 512, "height": 512}
            ).encode("utf-8")
            sd_req = urllib.request.Request(
                local_ep,
                data=sd_payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with _guarded_urlopen(
                sd_req,
                timeout=8.0,
                allow_private=True,
                allow_redirects=False,
                allow_loopback=True,
                allowed_loopback_ports=(7860,),
            ) as sd_resp:
                raw_sd, sd_truncated = _read_bounded(sd_resp, 16 * 1024 * 1024)
                if sd_truncated:
                    continue
                sd_data = json.loads(raw_sd.decode("utf-8"))
                if "images" in sd_data and sd_data["images"]:
                    img_bytes, data_uri = _decode_and_reencode_image_b64(
                        sd_data["images"][0]
                    )
                    out_file.write_bytes(img_bytes)
                    return True, data_uri, str(out_file), filename
        except Exception as local_exc:
            _log.debug("Local diffusion image fallback failed: %s", local_exc)

    if not online:
        return False, _OFFLINE_MODE_ERROR, None, None

    detail_summary = (
        "; ".join(backend_errors[:2])
        if backend_errors
        else "Free image servers are temporarily busy."
    )
    return (
        False,
        (
            f"Image service is temporarily busy ({detail_summary}). "
            "Please wait ~30-45 seconds and click Retry, switch to your local 'sd-turbo' model, "
            "or add a free Gemini / HuggingFace / Cloudflare key in Cloud AI."
        ),
        None,
        None,
    )
