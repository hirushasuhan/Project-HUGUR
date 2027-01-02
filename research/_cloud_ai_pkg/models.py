"""Internal models submodule for research.cloud_ai."""

from __future__ import annotations

import logging
import os
from typing import Any

from research._cloud_ai_pkg.catalog import CLOUD_PROVIDERS, VIRTUAL_MODELS
from research._cloud_ai_pkg.config import (
    get_provider_keys,
    load_cloud_config,
    save_cloud_config,
)
from research._cloud_ai_pkg.egress import (
    _extract_loopback_port,
    _validate_cloud_endpoint_url,
    add_trusted_loopback_port,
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

_log = logging.getLogger(__name__)

try:
    from research.internet_service import is_internet_enabled
except ImportError:

    def is_internet_enabled() -> bool:
        flag = os.environ.get("PAI_INTERNET_ENABLED", "1").strip().lower()
        return flag not in ("0", "false", "no", "off")


def set_custom_endpoint(url: str, allow_private: bool = False) -> None:
    """Set custom OpenAI-compatible endpoint URL after SSRF/scheme validation."""
    validated = _validate_cloud_endpoint_url(url, allow_private=allow_private)
    cfg = load_cloud_config()
    cfg["custom_endpoint"] = validated
    save_cloud_config(cfg)


def get_configured_models() -> list[dict[str, Any]]:
    """Return list of user-configured external models."""
    cfg = load_cloud_config()
    return cfg.get("configured_models", [])


def add_configured_model(
    model_name: str,
    provider_url: str,
    api_key: str,
    model_type: str = "chat",
    provider: str = "custom",
    allow_private: bool = False,
    trust_loopback_port: bool = False,
) -> dict[str, Any]:
    """Add or update a custom external cloud/image model."""
    m_name = (model_name or "").strip()
    p_url = _validate_cloud_endpoint_url(
        provider_url,
        allow_private=allow_private,
        trust_loopback_port=trust_loopback_port,
    )
    loopback_port = _extract_loopback_port(p_url)
    if trust_loopback_port and loopback_port is not None:
        add_trusted_loopback_port(loopback_port)
    key = (api_key or "").strip()
    m_type = (
        "image"
        if "image" in model_type.lower()
        or any(
            x in m_name.lower() for x in ("imagen", "dall-e", "sd", "flux", "diffusion")
        )
        else "chat"
    )
    prov = (provider or "custom").strip().lower()

    cfg = load_cloud_config()
    configured = cfg.get("configured_models", [])

    entry = {
        "model_name": m_name,
        "provider_url": p_url,
        "api_key": key,
        "model_type": m_type,
        "provider": prov,
    }

    existing_idx = next(
        (i for i, item in enumerate(configured) if item.get("model_name") == m_name), -1
    )
    if existing_idx >= 0:
        configured[existing_idx] = entry
    else:
        configured.append(entry)

    cfg["configured_models"] = configured
    keys = cfg.get("keys", {})
    if not isinstance(keys, dict):
        keys = {}
    if prov and key:
        existing_keys = keys.get(prov, [])
        if isinstance(existing_keys, str):
            existing_keys = [existing_keys] if existing_keys else []
        elif not isinstance(existing_keys, list):
            existing_keys = []
        if key not in existing_keys:
            existing_keys.append(key)
        keys[prov] = existing_keys
        if not cfg.get("active_provider"):
            cfg["active_provider"] = prov
    cfg["keys"] = keys

    if not cfg.get("active_model"):
        cfg["active_model"] = m_name
        cfg["active_provider"] = prov

    save_cloud_config(cfg)
    return entry


def remove_configured_model(model_name: str) -> bool:
    """Remove a configured external model by name."""
    m_name = (model_name or "").strip()
    cfg = load_cloud_config()
    configured = cfg.get("configured_models", [])
    new_list = [item for item in configured if item.get("model_name") != m_name]
    if len(new_list) == len(configured):
        return False
    cfg["configured_models"] = new_list
    if cfg.get("active_model") == m_name:
        cfg["active_model"] = new_list[0].get("model_name") if new_list else ""
    save_cloud_config(cfg)
    return True


def get_active_cloud_provider(cfg: dict[str, Any] | None = None) -> str | None:
    """Determine currently active cloud AI provider."""
    if cfg is None:
        cfg = load_cloud_config()
    active = cfg.get("active_provider")
    if active and active in CLOUD_PROVIDERS and get_provider_keys(active, cfg=cfg):
        return active
    for prov in (
        "gemini",
        "groq",
        "cerebras",
        "nvidia",
        "openrouter",
        "huggingface",
        "cohere",
        "deepseek",
        "mistral",
        "zhipu",
        "siliconflow",
        "ollama_cloud",
        "kilo",
        "llm7",
        "ovh",
        "pollinations",
    ):
        if get_provider_keys(prov, cfg=cfg):
            return prov
    return None


def get_active_cloud_model() -> str | None:
    """Get active cloud model name."""
    cfg = load_cloud_config()
    saved = cfg.get("active_model")
    if saved:
        return saved
    prov = get_active_cloud_provider(cfg=cfg)
    if prov:
        entry = CLOUD_PROVIDERS.get(prov)
        if entry:
            return entry.get("default_model")
    return None


def set_active_cloud_model(model_name: str) -> bool:
    """Set the active cloud model."""
    m_clean = (model_name or "").strip()
    if not m_clean:
        return False
    if not is_cloud_model(m_clean):
        return False

    cfg = load_cloud_config()
    if m_clean in VIRTUAL_MODELS:
        cfg["active_model"] = m_clean
        cfg["active_provider"] = "auto"
        save_cloud_config(cfg)
        return True

    matched_prov = None
    for prov, meta in CLOUD_PROVIDERS.items():
        prov_models = [m.lower() for m in meta.get("models", [])]
        if m_clean.lower() in prov_models:
            matched_prov = prov
            break
    if matched_prov:
        cfg["active_provider"] = matched_prov
    cfg["active_model"] = m_clean
    save_cloud_config(cfg)
    return True


def is_cloud_model(model_name: str) -> bool:
    """
    Check if model name corresponds to a known, configured, or virtual cloud model.
    Accurately distinguishes local Ollama models (e.g. deepseek-r1:7b, mistral:7b, llama3.2:3b)
    from true 3rd-party Cloud AI models.
    """
    m_lower = (model_name or "").strip().lower()
    if not m_lower:
        return False

    # 1. Virtual routing models
    if m_lower in VIRTUAL_MODELS or m_lower.startswith("auto:"):
        return True

    # 2. User-configured custom cloud models
    cfg = load_cloud_config()
    for cm in cfg.get("configured_models", []):
        if cm.get("model_name", "").lower() == m_lower:
            return True

    # 3. Local Ollama parameter-tagged models (e.g. deepseek-r1:7b, mistral:7b, llama3.2:1b, qwen2.5-coder:7b)
    # OpenRouter free models have a slash '/' and end with ':free' (e.g. meta-llama/llama-3.3-70b-instruct:free)
    if ":" in m_lower and not m_lower.endswith(":free") and "/" not in m_lower:
        return False

    # 4. Exact match against registered cloud provider models (e.g. deepseek-chat, deepseek-reasoner, gemini-2.5-flash)
    for _prov, meta in CLOUD_PROVIDERS.items():
        prov_models = [m.lower() for m in meta.get("models", [])]
        if m_lower in prov_models:
            return True

    # 5. Cloud-only prefixes (models that strictly only exist in cloud services)
    cloud_prefixes = ("gemini-", "gpt-", "claude-", "o1-", "o3-", "@cf/", "meta-llama/")
    if any(m_lower.startswith(p) for p in cloud_prefixes):
        return True

    return False


def has_usable_cloud_keys(cfg: dict[str, Any] | None = None) -> bool:
    """Return True if user has configured at least one commercial/free cloud provider API key."""
    if cfg is None:
        cfg = load_cloud_config()
    for prov, meta in CLOUD_PROVIDERS.items():
        if meta.get("zero_key", False):
            continue
        k_list = get_provider_keys(prov, cfg=cfg)
        if k_list and any(str(k).strip() for k in k_list):
            return True
    return False


def resolve_local_virtual_model(virtual_model: str, installed_models: list[str]) -> str:
    """
    Intelligently maps a virtual model directive ('auto', 'auto:fast', 'auto:smart', 'fusion')
    or an unavailable cloud model name to the optimal installed local Ollama model based on
    parameter sizing, domain keywords, and cognitive specialization:
      - Direct/partial name match (e.g. 'deepseek-r1' matches 'deepseek-r1:7b')
      - 'auto:fast' or 'flash'/'lite'/'mini': Ultra-low latency, smallest parameter size (e.g. 1b, 1.5b, 2b, 3b)
      - 'auto:smart' or 'reason'/'r1'/'pro': Deepest reasoning capability (e.g. DeepSeek R1, Qwen Coder, 7b, 8b, 14b)
      - 'auto' / 'fusion' or general: Balanced, highly reliable all-rounder
    """
    if not installed_models:
        return "llama3.2:3b"

    inst_map = {m.lower(): m for m in installed_models}
    inst_lower = list(inst_map.keys())

    vm = (virtual_model or "").lower().strip()

    # 1. Exact match or base-name match
    if vm in inst_map:
        return inst_map[vm]
    base_name = vm.split("/")[-1].split(":")[0]
    if base_name:
        for m in inst_lower:
            if base_name in m:
                return inst_map[m]

    def _find_first(patterns: list[str]) -> str | None:
        for pat in patterns:
            for m in inst_lower:
                if pat in m:
                    return inst_map[m]
        return None

    # 2. Semantic / domain affinity mapping
    if vm == "auto:fast" or any(
        k in vm
        for k in ("flash", "lite", "mini", "fast", "speed", "turbo", "small", "e2b")
    ):
        # Ultra low-latency, lightweight fast models: 1b -> 1.5b -> 2b -> 3b
        fast_patterns = [
            ":1b",
            "-1b",
            "1.5b",
            "e2b",
            ":2b",
            "-2b",
            ":3b",
            "-3b",
            "qwen2.5-coder:1.5b",
            "llama3.2:1b",
            "llama3.2:3b",
            "gemma4:e2b",
            "phi3:mini",
            "tiny",
        ]
        chosen = _find_first(fast_patterns)
        if chosen:
            return chosen
        return sorted(installed_models, key=len)[0]

    elif vm == "auto:smart" or any(
        k in vm
        for k in (
            "deepseek",
            "r1",
            "reason",
            "smart",
            "pro",
            "coder",
            "code",
            "bonsai",
            "ternary",
        )
    ):
        # Deep reasoning and code intelligence: Ternary Bonsai 2.5 -> DeepSeek R1 -> Coder -> 7b / 8b / 14b+
        smart_patterns = [
            "ternary-bonsai-2.5",
            "bonsai",
            "deepseek-r1",
            "r1:7b",
            "r1:8b",
            "r1:14b",
            "qwen2.5-coder:7b",
            "qwen2.5-coder:14b",
            "qwen2.5-coder:32b",
            "llama3.3",
            "llama3.1:8b",
            "mistral:7b",
            "qwen3.5:4b",
            ":14b",
            ":8b",
            ":7b",
            "reason",
        ]
        chosen = _find_first(smart_patterns)
        if chosen:
            return chosen
        return installed_models[0]

    else:  # "auto", "fusion", or default
        # Balanced all-rounder: Ternary Bonsai -> Coder -> DeepSeek -> Llama 3.2
        balanced_patterns = [
            "ternary-bonsai-2.5",
            "bonsai",
            "qwen2.5-coder:7b",
            "deepseek-r1:7b",
            "llama3.2:3b",
            "qwen3.5:4b",
            "mistral:7b",
            "llama3.1:8b",
            "llama3.2:1b",
            "qwen2.5-coder:1.5b",
        ]
        chosen = _find_first(balanced_patterns)
        if chosen:
            return chosen
        return installed_models[0]


def list_available_cloud_models() -> list[dict[str, Any]]:
    """List all supported and user-configured cloud models and their readiness state."""
    items: list[dict[str, Any]] = []
    cfg = load_cloud_config()
    seen_models = set()

    # 1. Virtual models
    for vm_id, vm_desc in VIRTUAL_MODELS.items():
        items.append(
            {
                "model": vm_id,
                "provider": "virtual",
                "display_provider": "HUGUR Virtual Model",
                "provider_url": "",
                "model_type": "chat",
                "has_key": True,
                "is_active": vm_id == cfg.get("active_model"),
                "description": vm_desc,
            }
        )
        seen_models.add(vm_id.lower())

    # 2. Configured custom models
    for cm in cfg.get("configured_models", []):
        m = cm.get("model_name", "").strip()
        if not m:
            continue
        seen_models.add(m.lower())
        items.append(
            {
                "model": m,
                "provider": cm.get("provider", "custom"),
                "display_provider": cm.get("provider", "custom").title(),
                "provider_url": cm.get("provider_url", ""),
                "model_type": cm.get("model_type", "chat"),
                "has_key": bool(cm.get("api_key")),
                "is_active": m == cfg.get("active_model"),
            }
        )

    # 3. Preset cloud providers
    for prov, meta in CLOUD_PROVIDERS.items():
        if prov == "custom":
            continue
        keys = get_provider_keys(prov, cfg=cfg)
        has_k = bool(keys)
        for m in meta.get("models", []):
            if m.lower() in seen_models:
                continue
            seen_models.add(m.lower())
            items.append(
                {
                    "model": m,
                    "provider": prov,
                    "display_provider": meta["display_name"],
                    "provider_url": meta.get("endpoint", ""),
                    "model_type": meta.get("type", "chat"),
                    "has_key": has_k,
                    "is_active": m == cfg.get("active_model"),
                    "speed_rank": meta.get("speed_rank", 70),
                    "intel_rank": meta.get("intel_rank", 70),
                }
            )
    return items
