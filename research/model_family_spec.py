"""Declarative Model FamilySpec Registry & Loss-Mask Verification Rules.

Adapted from `overmind-core/overmind` (`modal_shared/modelfam/spec.py` & `families.py`).
Pure stdlib-only metadata describing tool parsers, reasoning markers, Unsloth response-only
delimiters, packing constraints, and multimodal safeguards per model family.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Dict, Optional, Tuple


@dataclass(frozen=True)
class FamilySpec:
    key: str
    patterns: Tuple[str, ...]
    chat_template: str
    instruction_part: str
    response_part: str
    tool_call_parser: str = "hermes"
    reasoning_parser: Optional[str] = None
    packing: bool = True
    use_gradient_checkpointing: str = "unsloth"
    lora_load_in_4bit: bool = True
    natively_multimodal: bool = False
    lora_target_modules: Tuple[str, ...] = (
        "q_proj",
        "k_proj",
        "v_proj",
        "o_proj",
        "gate_proj",
        "up_proj",
        "down_proj",
    )
    force_mask_pairs: Tuple[Tuple[str, str], ...] = ()
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


QWEN3 = FamilySpec(
    key="qwen3",
    patterns=("qwen3", "qwen-3", "qwen2.5", "qwen-2.5", "bonsai"),
    chat_template="qwen-2.5",
    instruction_part="<|im_start|>user\n",
    response_part="<|im_start|>assistant\n",
    tool_call_parser="hermes",
    reasoning_parser="qwen3",
    notes="Uses <|im_start|>assistant response-only loss masking; hybrid Qwen3.5 full_attn KV tracked separately.",
)

GEMMA3 = FamilySpec(
    key="gemma3",
    patterns=("gemma3", "gemma-3"),
    chat_template="gemma-3",
    instruction_part="<start_of_turn>user\n",
    response_part="<start_of_turn>model\n",
    tool_call_parser="hermes",
    notes="Mask <start_of_turn>user turns cleanly; compatible with FastModel.",
)

GEMMA4 = FamilySpec(
    key="gemma4",
    patterns=("gemma4", "gemma-4"),
    chat_template="gemma-4",
    instruction_part="<|turn>user\n",
    response_part="<|turn>model\n",
    tool_call_parser="gemma4",
    packing=False,
    use_gradient_checkpointing="False",
    natively_multimodal=True,
    force_mask_pairs=(("<|tool_response>", "<tool_response|>"),),
    notes="Disables packing & Unsloth GC offload mismatch; force-masks <|tool_response> blocks.",
)

LLAMA3 = FamilySpec(
    key="llama3",
    patterns=("llama-3", "llama3"),
    chat_template="llama-3.1",
    instruction_part="<|start_header_id|>user<|end_header_id|>\n\n",
    response_part="<|start_header_id|>assistant<|end_header_id|>\n\n",
    tool_call_parser="llama3_json",
    notes="Masks header preamble up to assistant header end token.",
)

PHI4 = FamilySpec(
    key="phi4",
    patterns=("phi-4", "phi4"),
    chat_template="phi-4",
    instruction_part="<|im_start|>user<|im_sep|>",
    response_part="<|im_start|>assistant<|im_sep|>",
    tool_call_parser="phi4",
    notes="Normalizes system tools without unsafe remote code.",
)

GPT_OSS = FamilySpec(
    key="gpt_oss",
    patterns=("gpt-oss",),
    chat_template="gpt-oss",
    instruction_part="<|start|>user<|message|>",
    response_part="<|start|>assistant<|message|>",
    tool_call_parser="openai",
    reasoning_parser="openai_gptoss",
    force_mask_pairs=(("<|start|>functions.", "<|end|>"),),
    notes="Harmony tool format; masks <|start|>functions.* tool observation spans.",
)

ALL_FAMILY_SPECS: Tuple[FamilySpec, ...] = (
    GEMMA4,
    GEMMA3,
    GPT_OSS,
    PHI4,
    LLAMA3,
    QWEN3,
)


def match_family_spec(model_id: str) -> FamilySpec:
    low = (model_id or "").lower()
    for spec in ALL_FAMILY_SPECS:
        if any(pat in low for pat in spec.patterns):
            return spec
    return QWEN3
