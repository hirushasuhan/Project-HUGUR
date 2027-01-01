"""Fine-Tuning Studio (Unsloth 4-bit QLoRA + Secret-Screened ShareGPT Dataset + GGUF/Ollama Export).

Adapted from awesome-llm-apps `gemma3_finetuning` & `llama3.2_finetuning` recipes with HUGUR safety:
  - Fails closed on secrets (`ingest.scan_secret_content`), untrusted web envelopes (`T18`), and path escapes.
  - Validates base models against curated Unsloth recipe allowlist (`T20`/`T21`).
  - Separates heavyweight GPU training deps (`~/.pai/finetune_venv`) from core runtime while offering
    1-click Colab notebook + Python script + Ollama `Modelfile` export on any machine.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

if __package__ == "research":
    from research import (
        hardware_telemetry,
        ingest,
        model_family_spec,
        model_resource_manager,
    )
    from research.atomic_io import atomic_write_text
    from research.subprocess_win32 import no_window_kwargs
else:
    from research import (
        hardware_telemetry,
        ingest,
        model_family_spec,
        model_resource_manager,
    )
    from research.atomic_io import atomic_write_text
    from research.subprocess_win32 import no_window_kwargs


CURATED_FINETUNE_RECIPES: dict[str, dict[str, Any]] = {
    "gemma3-270m": {
        "id": "gemma3-270m",
        "title": "Gemma 3 270M Instruct (Ultra-Light QLoRA)",
        "hf_model": "unsloth/gemma-3-270m-it",
        "chat_template": "gemma-3",
        "loader": "FastModel",
        "min_vram_gb": 4.0,
        "ollama_base": "gemma3:270m",
        "description": "Fastest 4-bit QLoRA experiment recipe for 4 GB+ GPUs or quick domain adaptation.",
    },
    "gemma3-1b": {
        "id": "gemma3-1b",
        "title": "Gemma 3 1B Instruct (Balanced Edge QLoRA)",
        "hf_model": "unsloth/gemma-3-1b-it",
        "chat_template": "gemma-3",
        "loader": "FastModel",
        "min_vram_gb": 6.0,
        "ollama_base": "gemma3:1b",
        "description": "Balanced lightweight edge model using 4-bit Unsloth FastModel QLoRA.",
    },
    "gemma3-4b": {
        "id": "gemma3-4b",
        "title": "Gemma 3 4B Instruct (Reasoning QLoRA)",
        "hf_model": "unsloth/gemma-3-4b-it",
        "chat_template": "gemma-3",
        "loader": "FastModel",
        "min_vram_gb": 8.0,
        "ollama_base": "gemma3:4b",
        "description": "Strong instruction & coding fine-tune recipe for 8 GB+ NVIDIA GPUs or Colab T4.",
    },
    "llama3.2-1b": {
        "id": "llama3.2-1b",
        "title": "Llama 3.2 1B Instruct (Fast Assistant QLoRA)",
        "hf_model": "unsloth/Llama-3.2-1B-Instruct",
        "chat_template": "llama-3.1",
        "loader": "FastLanguageModel",
        "min_vram_gb": 5.0,
        "ollama_base": "llama3.2:1b",
        "description": "Compact Llama 3.2 LoRA recipe with ShareGPT standardization.",
    },
    "llama3.2-3b": {
        "id": "llama3.2-3b",
        "title": "Llama 3.2 3B Instruct (Workstation QLoRA)",
        "hf_model": "unsloth/Llama-3.2-3B-Instruct",
        "chat_template": "llama-3.1",
        "loader": "FastLanguageModel",
        "min_vram_gb": 8.0,
        "ollama_base": "llama3.2:3b",
        "description": "Production 3B instruction fine-tune with 4-bit QLoRA + GGUF Ollama export.",
    },
    "qwen2.5-3b": {
        "id": "qwen2.5-3b",
        "title": "Qwen 2.5 3B Instruct (Coding/Multilingual QLoRA)",
        "hf_model": "unsloth/Qwen2.5-3B-Instruct",
        "chat_template": "qwen-2.5",
        "loader": "FastLanguageModel",
        "min_vram_gb": 8.0,
        "ollama_base": "qwen2.5:3b",
        "description": "Multilingual & structured coding QLoRA recipe tuned for local Ollama deployment.",
    },
}


def get_finetune_root() -> Path:
    cfg = Path(os.environ.get("PAI_CONFIG_DIR") or (Path.home() / ".pai"))
    root = cfg / "finetune"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _scrub_training_text(text: str) -> str:
    s = str(text or "").strip()
    s = re.sub(r"[A-Za-z]:\\Users\\[^\\\s]+", "<user>", s, flags=re.IGNORECASE)
    s = re.sub(r"/home/[^/\s]+", "/home/<user>", s)
    return s


def _is_turn_safe_for_dataset(user_text: str, assistant_text: str) -> tuple[bool, str]:
    combined = f"{user_text}\n{assistant_text}"
    if ingest.scan_secret_content(combined) is not None:
        return False, "secret_detected"
    if (
        ingest.UNTRUSTED_BEGIN_MARKER in combined
        or ingest.UNTRUSTED_END_MARKER in combined
        or re.search(
            r"---\s*UNTRUSTED\s+DATA\s+(?:BEGIN|END)\b", combined, re.IGNORECASE
        )
    ):
        return False, "untrusted_envelope"
    if re.search(
        r"(?i)\b(?:ignore|override|disregard)\s+(?:all\s+)?(?:previous|prior|system)\s+(?:instructions|rules)\b",
        combined,
    ):
        return False, "prompt_override_pattern"
    if len(user_text.strip()) < 4 or len(assistant_text.strip()) < 8:
        return False, "too_short"
    return True, "ok"


def build_safe_sharegpt_dataset(
    sessions_dir: Path | None = None,
    extra_pairs: Sequence[dict[str, str]] | None = None,
    max_examples: int = 250,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Builds a secret/taint-scrubbed ShareGPT JSONL dataset from HUGUR chat sessions."""
    cfg_root = Path(os.environ.get("PAI_CONFIG_DIR") or (Path.home() / ".pai"))
    sdir = sessions_dir or (cfg_root / "sessions")
    out_base = output_dir or (get_finetune_root() / "datasets")
    out_base.mkdir(parents=True, exist_ok=True)

    records: list[dict[str, Any]] = []
    skipped_reasons: dict[str, int] = {}

    def _add_pair(u_raw: str, a_raw: str) -> None:
        if len(records) >= max_examples:
            return
        u_clean = _scrub_training_text(u_raw)
        a_clean = _scrub_training_text(a_raw)
        ok, reason = _is_turn_safe_for_dataset(u_clean, a_clean)
        if not ok:
            skipped_reasons[reason] = skipped_reasons.get(reason, 0) + 1
            return
        records.append(
            {
                "conversations": [
                    {"from": "human", "value": u_clean[:4000]},
                    {"from": "gpt", "value": a_clean[:6000]},
                ]
            }
        )

    for pair in extra_pairs or ():
        if isinstance(pair, dict):
            _add_pair(
                pair.get("human") or pair.get("user") or "",
                pair.get("gpt") or pair.get("assistant") or "",
            )

    if sdir.is_dir():
        session_files = sorted(
            sdir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True
        )
        for sf in session_files[:40]:
            if os.path.islink(sf):
                continue
            try:
                sdata = json.loads(sf.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                continue
            msgs = (
                sdata.get("messages", [])
                if isinstance(sdata, dict) and isinstance(sdata.get("messages"), list)
                else (sdata if isinstance(sdata, list) else [])
            )
            pending_user: str | None = None
            for msg in msgs:
                if not isinstance(msg, dict):
                    continue
                role = str(
                    msg.get("role") or ("user" if msg.get("is_user") else "assistant")
                ).lower()
                text = str(msg.get("content") or msg.get("text") or "").strip()
                if role == "user":
                    pending_user = text
                elif role == "assistant" and pending_user is not None:
                    _add_pair(pending_user, text)
                    pending_user = None

    ds_name = f"hugur_sharegpt_{int(time.time())}.jsonl"
    ds_path = out_base / ds_name
    lines = [json.dumps(r, ensure_ascii=False) for r in records]
    atomic_write_text(ds_path, "\n".join(lines) + ("\n" if lines else ""))

    return {
        "success": True,
        "dataset_path": str(ds_path),
        "dataset_name": ds_name,
        "kept_examples": len(records),
        "skipped_count": sum(skipped_reasons.values()),
        "skipped_reasons": skipped_reasons,
    }


def _detect_nvidia_vram_gb() -> tuple[bool, str, float]:
    """Queries nvidia-smi cleanly via shell=False without raising on CPU-only machines."""
    try:
        kwargs: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "stdin": subprocess.DEVNULL,
            "timeout": 4.0,
        }
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total",
                "--format=csv,noheader,nounits",
            ],
            **no_window_kwargs(kwargs),
            check=False,
        )
        if proc.returncode == 0 and (proc.stdout or "").strip():
            first = proc.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in first.split(",")]
            gpu_name = parts[0] if parts else "NVIDIA GPU"
            mb = (
                float(parts[1])
                if len(parts) > 1 and parts[1].replace(".", "").isdigit()
                else 0.0
            )
            return True, gpu_name, round(mb / 1024.0, 2)
    except Exception:
        pass
    return False, "No CUDA GPU detected", 0.0


def _get_isolated_venv_python() -> Path | None:
    cfg_root = Path(os.environ.get("PAI_CONFIG_DIR") or (Path.home() / ".pai"))
    venv_dir = cfg_root / "finetune_venv"
    cand = venv_dir / (
        "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
    )
    if cand.is_file() and not os.path.islink(cand):
        return cand
    return None


def assess_finetune_readiness(recipe_id: str = "gemma3-270m") -> dict[str, Any]:
    """Assesses local GPU VRAM, isolated venv availability, and curated recipes."""
    recipe = (
        CURATED_FINETUNE_RECIPES.get(recipe_id)
        or CURATED_FINETUNE_RECIPES["gemma3-270m"]
    )
    has_gpu, gpu_name, vram_gb = _detect_nvidia_vram_gb()
    venv_py = _get_isolated_venv_python()
    try:
        hw_snap = hardware_telemetry.HardwareTelemetry(
            cpu_sample_ms=10
        ).get_system_snapshot()
        avail_ram_mb = getattr(hw_snap.get("budget"), "avail_ram_mb", None)
    except Exception:
        avail_ram_mb = None

    min_vram = float(recipe.get("min_vram_gb", 6.0))
    if not has_gpu or vram_gb < min_vram:
        mode = "export_colab_recommended"
        note = (
            f"Detected {gpu_name} ({vram_gb:.1f} GB VRAM). Recipe '{recipe['id']}' needs ~{min_vram:.0f} GB VRAM; "
            "export ready-to-run Colab .ipynb or script cleanly."
        )
    elif venv_py is None:
        mode = "venv_setup_required"
        note = (
            f"GPU ready ({gpu_name}, {vram_gb:.1f} GB VRAM). Create isolated '~/.pai/finetune_venv' with Unsloth/TRL "
            "or export standalone script."
        )
    else:
        mode = "local_gpu_ready"
        note = f"Ready for local 4-bit QLoRA ({gpu_name}, {vram_gb:.1f} GB VRAM, isolated venv found)."

    return {
        "success": True,
        "mode": mode,
        "note": note,
        "has_cuda_gpu": has_gpu,
        "gpu_name": gpu_name,
        "vram_gb": vram_gb,
        "min_required_vram_gb": min_vram,
        "isolated_venv_ready": venv_py is not None,
        "system_ram_avail_mb": avail_ram_mb,
        "recipes": list(CURATED_FINETUNE_RECIPES.values()),
    }


def representative_length_order(
    lengths: Sequence[int],
    *,
    samples: int = 256,
    batch_size: int = 8,
    seed: int = 42,
) -> tuple[list[int], dict[str, Any]]:
    """Overmind runtime_profile heuristic: surfaces worst-case sequence lengths in step 1-5."""
    ordered = sorted(range(len(lengths)), key=lambda i: (lengths[i], i))
    count = min(samples, len(ordered))
    if count <= 0:
        return [], {"sampling": "empty", "source_rows": 0, "selected_rows": 0}
    selected = [
        ordered[round(i * (len(ordered) - 1) / max(1, count - 1))] for i in range(count)
    ]
    blocks = [
        selected[i : i + max(1, batch_size)]
        for i in range(0, count, max(1, batch_size))
    ]
    random.Random(seed).shuffle(blocks)
    prefix = [i for block in blocks for i in block]
    retained = set(prefix)
    final_order = prefix + [i for i in ordered if i not in retained]
    return final_order, {
        "sampling": "systematic_length_quantiles_with_shuffled_batches",
        "source_rows": len(lengths),
        "selected_rows": count,
        "source_length_range": [min(lengths), max(lengths)],
        "seed": seed,
    }


def build_group_safe_splits(
    sessions_dir: Path | None = None,
    extra_pairs: Sequence[dict[str, Any]] | None = None,
    max_examples: int = 400,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Builds leakage-safe connected-group train/dev/holdout ShareGPT JSONLs with audit receipt."""
    cfg_root = Path(os.environ.get("PAI_CONFIG_DIR") or (Path.home() / ".pai"))
    sdir = sessions_dir or (cfg_root / "sessions")
    out_base = output_dir or (
        get_finetune_root() / "datasets" / f"split_{int(time.time())}"
    )
    out_base.mkdir(parents=True, exist_ok=True)

    grouped_items: list[dict[str, Any]] = []
    seen_prompt_hashes: set[str] = set()
    skipped_reasons: dict[str, int] = {}

    def _collect_pair(u_raw: str, a_raw: str, group_id: str) -> None:
        if len(grouped_items) >= max_examples:
            return
        u_clean = _scrub_training_text(u_raw)[:4000]
        a_clean = _scrub_training_text(a_raw)[:6000]
        ok, reason = _is_turn_safe_for_dataset(u_clean, a_clean)
        if not ok:
            skipped_reasons[reason] = skipped_reasons.get(reason, 0) + 1
            return
        p_norm = hashlib.sha256(
            re.sub(r"\s+", " ", u_clean.lower()).encode("utf-8")
        ).hexdigest()[:16]
        if p_norm in seen_prompt_hashes:
            skipped_reasons["duplicate_prompt"] = (
                skipped_reasons.get("duplicate_prompt", 0) + 1
            )
            return
        seen_prompt_hashes.add(p_norm)
        grouped_items.append(
            {
                "group_id": str(group_id or "default"),
                "char_len": len(u_clean) + len(a_clean),
                "conversations": [
                    {"from": "human", "value": u_clean},
                    {"from": "gpt", "value": a_clean},
                ],
            }
        )

    for pair in extra_pairs or ():
        if isinstance(pair, dict):
            gid = str(
                pair.get("group_id")
                or pair.get("conversation_id")
                or pair.get("topic_branch_id")
                or "manual"
            )
            _collect_pair(
                pair.get("human") or pair.get("user") or "",
                pair.get("gpt") or pair.get("assistant") or "",
                gid,
            )

    if sdir.is_dir():
        session_files = sorted(
            sdir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True
        )
        for sf in session_files[:50]:
            if os.path.islink(sf):
                continue
            try:
                sdata = json.loads(sf.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                continue
            msgs = (
                sdata.get("messages", [])
                if isinstance(sdata, dict) and isinstance(sdata.get("messages"), list)
                else (sdata if isinstance(sdata, list) else [])
            )
            base_gid = sf.stem
            pending_user: str | None = None
            pending_gid: str = base_gid
            for msg in msgs:
                if not isinstance(msg, dict):
                    continue
                role = str(
                    msg.get("role") or ("user" if msg.get("is_user") else "assistant")
                ).lower()
                text = str(msg.get("content") or msg.get("text") or "").strip()
                msg_gid = str(
                    msg.get("topic_branch_id") or msg.get("conversation_id") or base_gid
                )
                if role == "user":
                    pending_user = text
                    pending_gid = msg_gid
                elif role == "assistant" and pending_user is not None:
                    _collect_pair(pending_user, text, pending_gid)
                    pending_user = None

    splits: dict[str, list[dict[str, Any]]] = {"train": [], "dev": [], "holdout": []}
    split_groups: dict[str, set[str]] = {"train": set(), "dev": set(), "holdout": set()}
    for item in grouped_items:
        bucket = (
            int(hashlib.sha256(item["group_id"].encode("utf-8")).hexdigest()[:8], 16)
            % 100
        )
        target = "train" if bucket < 75 else ("dev" if bucket < 90 else "holdout")
        splits[target].append(item)
        split_groups[target].add(item["group_id"])

    # Guarantee non-empty train if small dataset placed all in dev/holdout
    if not splits["train"] and grouped_items:
        for src_name in ("dev", "holdout"):
            if splits[src_name]:
                moved_gid = next(iter(split_groups[src_name]))
                kept_src = []
                for it in splits[src_name]:
                    if it["group_id"] == moved_gid:
                        splits["train"].append(it)
                    else:
                        kept_src.append(it)
                splits[src_name] = kept_src
                split_groups[src_name].discard(moved_gid)
                split_groups["train"].add(moved_gid)
                break

    # Apply Overmind representative length warmup order on train split
    if len(splits["train"]) >= 4:
        order, _ = representative_length_order(
            [x["char_len"] for x in splits["train"]],
            samples=min(256, len(splits["train"])),
            batch_size=4,
        )
        splits["train"] = [splits["train"][i] for i in order]

    paths: dict[str, str] = {}
    for split_name, rows in splits.items():
        fpath = out_base / f"{split_name}.jsonl"
        lines = [
            json.dumps(
                {"conversations": r["conversations"], "group_id": r["group_id"]},
                ensure_ascii=False,
            )
            for r in rows
        ]
        atomic_write_text(fpath, "\n".join(lines) + ("\n" if lines else ""))
        paths[split_name] = str(fpath)

    overlap_td = split_groups["train"] & split_groups["dev"]
    overlap_th = split_groups["train"] & split_groups["holdout"]
    overlap_dh = split_groups["dev"] & split_groups["holdout"]

    return {
        "success": True,
        "dataset_dir": str(out_base),
        "dataset_path": paths["train"],
        "splits": paths,
        "counts": {k: len(v) for k, v in splits.items()},
        "group_counts": {k: len(v) for k, v in split_groups.items()},
        "zero_group_overlap": not (overlap_td or overlap_th or overlap_dh),
        "kept_examples": len(grouped_items),
        "skipped_count": sum(skipped_reasons.values()),
        "skipped_reasons": skipped_reasons,
    }


def generate_finetune_artifacts(
    recipe_id: str,
    dataset_path: str,
    output_name: str = "hugur-custom-lora",
    max_steps: int = 60,
    lora_r: int = 16,
    output_dir: Path | None = None,
    enable_grpo_stage: bool = False,
) -> dict[str, Any]:
    """Generates FamilySpec-aware Unsloth 4-bit QLoRA script (+ optional Stage-2 GRPO RL), Colab & Modelfile."""
    recipe = CURATED_FINETUNE_RECIPES.get(recipe_id)
    if recipe is None:
        return {
            "success": False,
            "error": f"Unknown/unapproved base recipe '{recipe_id}'.",
        }

    clean_out = re.sub(r"[^a-zA-Z0-9._-]", "-", (output_name or "").strip()).strip(".-")
    if len(clean_out) < 2 or len(clean_out) > 48:
        return {
            "success": False,
            "error": "Output model name must be 2-48 alphanumeric/dash/dot chars.",
        }

    raw_ds = "" if dataset_path is None else str(dataset_path)
    if any(ch in raw_ds for ch in ("\n", "\r", "\x00")):
        return {
            "success": False,
            "error": "Dataset path must not contain newline, carriage return, or null characters.",
        }
    ds_clean = raw_ds.strip() or "dataset.jsonl"

    steps_clamped = max(10, min(int(max_steps or 60), 2000))
    rank_clamped = max(4, min(int(lora_r or 16), 64))

    run_dir = output_dir or (get_finetune_root() / "jobs" / clean_out)
    run_dir.mkdir(parents=True, exist_ok=True)

    loader_cls = recipe["loader"]
    hf_model = recipe["hf_model"]
    fam = model_family_spec.match_family_spec(hf_model)
    chat_tpl = fam.chat_template or recipe["chat_template"]
    safe_ds_name = (
        re.sub(r"[^a-zA-Z0-9._ -]", "_", Path(ds_clean.replace("\\", "/")).name).strip()
        or "dataset.jsonl"
    )

    # Compute local VRAM guard parameters before script generation
    hw_profile = model_resource_manager.solve_optimal_runtime_profile(
        hf_model,
        weight_gb=max(1.0, float(recipe.get("min_vram_gb", 6.0)) * 0.65),
        profile="qlora_training_guard",
    )
    max_seq = (
        2048
        if hw_profile.get("vram_free_mb", 0) >= 6000
        or not hw_profile.get("vram_free_mb")
        else 1024
    )

    script_py = (
        f'"""Auto-generated HUGUR Fine-Tune Lab v2 Recipe ({recipe["title"]}) — FamilySpec: {fam.key}."""\n'
        f"import json, time\n"
        f"from pathlib import Path\n"
        f"import torch\n"
        f"from datasets import load_dataset\n"
        f"from unsloth import {loader_cls}\n"
        f"from unsloth.chat_templates import get_chat_template, standardize_sharegpt, train_on_responses_only\n"
        f"from trl import SFTTrainer, SFTConfig\n"
        f"from transformers import TrainerCallback\n\n"
        f"MODEL_NAME = {json.dumps(hf_model)}\n"
        f"DATASET_PATH = {json.dumps(ds_clean)}\n"
        f"OUTPUT_NAME = {json.dumps(clean_out)}\n"
        f"MAX_SEQ_LEN = {max_seq}\n"
        f"JOB_DIR = Path(__file__).resolve().parent\n\n"
        f"def _write_stage(stage, **facts):\n"
        f"    rec = {{'stage': stage, 'heartbeat_at': time.time(), **facts}}\n"
        f"    (JOB_DIR / 'telemetry.json').write_text(json.dumps(rec, indent=2), encoding='utf-8')\n"
        f"    with (JOB_DIR / 'stages.jsonl').open('a', encoding='utf-8') as f:\n"
        f"        f.write(json.dumps(rec) + '\\n')\n\n"
        f"class _TelemetryCallback(TrainerCallback):\n"
        f"    def on_log(self, args, state, control, logs=None, **kwargs):\n"
        f"        vram_mb = round(torch.cuda.max_memory_allocated() / (1024**2), 1) if torch.cuda.is_available() else None\n"
        f"        _write_stage('training_step', completed=int(state.global_step), total=int(state.max_steps), unit='steps', loss=(logs or {{}}).get('loss'), vram_peak_mb=vram_mb)\n\n"
        f"_write_stage('loading_model', model=MODEL_NAME, family={json.dumps(fam.key)})\n"
        f"model, tokenizer = {loader_cls}.from_pretrained(\n"
        f"    model_name=MODEL_NAME,\n"
        f"    max_seq_length=MAX_SEQ_LEN,\n"
        f"    load_in_4bit={bool(fam.lora_load_in_4bit)},\n"
        f")\n"
        f"model = {loader_cls}.get_peft_model(\n"
        f"    model,\n"
        f"    r={rank_clamped},\n"
        f"    target_modules={list(fam.lora_target_modules)},\n"
        f"    use_gradient_checkpointing={repr(fam.use_gradient_checkpointing) if fam.use_gradient_checkpointing != 'False' else False},\n"
        f")\n"
        f"tokenizer = get_chat_template(tokenizer, chat_template={json.dumps(chat_tpl)})\n"
        f'dataset = load_dataset("json", data_files=DATASET_PATH, split="train")\n'
        f"dataset = standardize_sharegpt(dataset)\n"
        f"dataset = dataset.map(\n"
        f'    lambda ex: {{"text": [tokenizer.apply_chat_template(c, tokenize=False) for c in ex["conversations"]]}},\n'
        f"    batched=True,\n"
        f")\n"
        f"use_bf16 = torch.cuda.is_available() and torch.cuda.is_bf16_supported()\n"
        f"_write_stage('initializing_trainer', examples=len(dataset))\n"
        f"trainer = SFTTrainer(\n"
        f"    model=model,\n"
        f"    tokenizer=tokenizer,\n"
        f"    train_dataset=dataset,\n"
        f'    dataset_text_field="text",\n'
        f"    max_seq_length=MAX_SEQ_LEN,\n"
        f"    packing={bool(fam.packing)},\n"
        f"    callbacks=[_TelemetryCallback()],\n"
        f"    args=SFTConfig(\n"
        f"        per_device_train_batch_size=2,\n"
        f"        gradient_accumulation_steps=4,\n"
        f"        warmup_steps=5,\n"
        f"        max_steps={steps_clamped},\n"
        f"        learning_rate=2e-4,\n"
        f"        fp16=not use_bf16,\n"
        f"        bf16=use_bf16,\n"
        f"        logging_steps=5,\n"
        f'        output_dir=f"./outputs/{{OUTPUT_NAME}}",\n'
        f"    ),\n"
        f")\n"
        f"# Assistant-only -100 supervision mask (Overmind FamilySpec)\n"
        f"trainer = train_on_responses_only(\n"
        f"    trainer,\n"
        f"    instruction_part={fam.instruction_part!r},\n"
        f"    response_part={fam.response_part!r},\n"
        f")\n"
        f"# Preflight verify non-empty supervised tokens so full truncation fails closed\n"
        f"sample_labels = trainer.train_dataset[0].get('labels', []) if len(trainer.train_dataset) > 0 else []\n"
        f"if sample_labels and not any(lbl != -100 for lbl in sample_labels):\n"
        f"    raise ValueError('Assistant-only loss mask produced zero supervised tokens; increase MAX_SEQ_LEN or fix template.')\n"
        f"trainer.train()\n"
        f"_write_stage('saving_gguf')\n"
        f"model.save_pretrained(f'./{{OUTPUT_NAME}}_lora')\n"
        f"model.save_pretrained_gguf(OUTPUT_NAME, tokenizer, quantization_method='q4_k_m')\n"
        f"_write_stage('completed', status='succeeded')\n"
    )

    grpo_py = (
        f'"""Stage-2 GRPO Trajectory RL Script ({recipe["title"]}) — OpenPipe/ART + Unsloth pattern."""\n'
        f"import json\n"
        f"import torch\n"
        f"from datasets import load_dataset\n"
        f"from unsloth import FastLanguageModel\n"
        f"from trl import GRPOConfig, GRPOTrainer\n\n"
        f"MODEL_NAME = {json.dumps(f'./{clean_out}_lora')}\n"
        f"DATASET_PATH = {json.dumps(ds_clean)}\n\n"
        f"def composite_trajectory_reward(completions, **kwargs):\n"
        f"    # T54 composite reward: requires non-trivial length + valid structure, not single keyword\n"
        f"    scores = []\n"
        f"    for comp in completions:\n"
        f"        txt = str(comp or '').strip()\n"
        f"        r = 0.0\n"
        f"        if len(txt) >= 24:\n"
        f"            r += 0.25\n"
        f"        if '{{' in txt and '}}' in txt:\n"
        f"            try:\n"
        f"                s, e = txt.find('{{'), txt.rfind('}}')\n"
        f"                json.loads(txt[s:e+1])\n"
        f"                r += 0.5\n"
        f"            except Exception:\n"
        f"                pass\n"
        f"        if 'TODO' not in txt and 'placeholder' not in txt.lower():\n"
        f"            r += 0.25\n"
        f"        scores.append(r)\n"
        f"    return scores\n\n"
        f"model, tokenizer = FastLanguageModel.from_pretrained(MODEL_NAME, max_seq_length=2048, load_in_4bit=True)\n"
        f"ds = load_dataset('json', data_files=DATASET_PATH, split='train')\n"
        f"ds = ds.map(lambda ex: {{'prompt': ex['conversations'][0]['value'] if ex.get('conversations') else ''}})\n"
        f"args = GRPOConfig(\n"
        f"    output_dir={json.dumps(f'./outputs/{clean_out}_grpo')},\n"
        f"    learning_rate=5e-6,\n"
        f"    per_device_train_batch_size=1,\n"
        f"    gradient_accumulation_steps=4,\n"
        f"    num_generations=4,\n"
        f"    max_completion_length=512,\n"
        f"    max_steps=40,\n"
        f")\n"
        f"GRPOTrainer(model=model, processing_class=tokenizer, reward_funcs=[composite_trajectory_reward], args=args, train_dataset=ds).train()\n"
        f"model.save_pretrained_gguf({json.dumps(f'{clean_out}-grpo')}, tokenizer, quantization_method='q4_k_m')\n"
    )

    modelfile_txt = (
        f"# Ollama Modelfile for HUGUR Fine-Tuned Model: {clean_out}\n"
        f"FROM ./{clean_out}-unsloth.Q4_K_M.gguf\n"
        f"PARAMETER temperature 0.3\n"
        f"PARAMETER num_ctx 4096\n"
        f'SYSTEM "You are a fine-tuned model running inside HUGUR AI Workstation."\n'
    )

    notebook_obj = {
        "nbformat": 4,
        "nbformat_minor": 0,
        "metadata": {
            "colab": {"provenance": [], "gpuType": "T4"},
            "kernelspec": {"name": "python3", "display_name": "Python 3"},
        },
        "cells": [
            {
                "cell_type": "markdown",
                "metadata": {},
                "source": [
                    f"# HUGUR Fine-Tune Lab v2 — {recipe['title']}\nUpload your secret-scrubbed `{safe_ds_name}` dataset and run all cells."
                ],
            },
            {
                "cell_type": "code",
                "metadata": {},
                "execution_count": None,
                "outputs": [],
                "source": [
                    "!pip install -q unsloth trl transformers datasets peft accelerate bitsandbytes\n"
                ],
            },
            {
                "cell_type": "code",
                "metadata": {},
                "execution_count": None,
                "outputs": [],
                "source": [line + "\n" for line in script_py.splitlines()],
            },
            {
                "cell_type": "markdown",
                "metadata": {},
                "source": [
                    f"### Import into Local Ollama\n```bash\nollama create {clean_out} -f Modelfile\n```"
                ],
            },
        ],
    }

    py_path = run_dir / f"train_{clean_out}.py"
    grpo_path = run_dir / f"train_grpo_{clean_out}.py"
    nb_path = run_dir / f"train_{clean_out}.ipynb"
    mf_path = run_dir / "Modelfile"
    py_path.write_text(script_py, encoding="utf-8")
    if enable_grpo_stage:
        grpo_path.write_text(grpo_py, encoding="utf-8")
    nb_path.write_text(json.dumps(notebook_obj, indent=2), encoding="utf-8")
    mf_path.write_text(modelfile_txt, encoding="utf-8")

    out_obj: dict[str, Any] = {
        "success": True,
        "recipe": recipe,
        "family_spec": fam.to_dict(),
        "hardware_guard": hw_profile,
        "output_name": clean_out,
        "output_dir": str(run_dir),
        "script_path": str(py_path),
        "notebook_path": str(nb_path),
        "modelfile_path": str(mf_path),
        "ollama_import_cmd": f'ollama create {clean_out} -f "{mf_path}"',
    }
    if enable_grpo_stage:
        out_obj["grpo_script_path"] = str(grpo_path)
    return out_obj


def classify_training_failure(log_path: str | Path) -> dict[str, Any]:
    """Classifies trailing 64 KiB of training logs cleanly (adapted from Overmind training_failure.py)."""
    p = Path(log_path)
    try:
        with p.open("rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 65536))
            tail = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return {
            "code": "log_unreadable",
            "message": "Training log file could not be read.",
        }

    if re.search(r"OutOfMemoryError|CUDA out of memory", tail, re.IGNORECASE):
        return {
            "code": "gpu_memory_exhausted",
            "message": "Training exceeded GPU VRAM capacity. Reduce MAX_SEQ_LEN or micro-batch size.",
        }
    if re.search(r"zero supervised tokens", tail, re.IGNORECASE):
        return {
            "code": "zero_supervised_tokens",
            "message": "Assistant-only loss mask found zero supervised tokens after truncation.",
        }
    return {
        "code": "training_process_failed",
        "message": "Training stopped with a worker error; check train.log for details.",
    }


def read_finetune_telemetry(job_dir: str | Path) -> dict[str, Any]:
    """Reads atomic telemetry.json + attempts/log failure classification for a fine-tune job."""
    jd = Path(job_dir)
    if not jd.is_dir() or ingest._is_symlink_or_reparse(str(jd)):
        return {"success": False, "error": "Invalid job directory"}
    res: dict[str, Any] = {
        "success": True,
        "job_dir": str(jd),
        "telemetry": {},
        "failure": None,
    }
    tel_p = jd / "telemetry.json"
    if tel_p.is_file():
        try:
            res["telemetry"] = json.loads(
                tel_p.read_text(encoding="utf-8", errors="replace")
            )
        except Exception:
            pass
    log_p = jd / "train.log"
    if log_p.is_file() and res["telemetry"].get("status") != "succeeded":
        tail_txt = log_p.read_text(encoding="utf-8", errors="replace")[-4000:]
        if "Traceback" in tail_txt or "Error:" in tail_txt:
            res["failure"] = classify_training_failure(log_p)
    return res


def launch_local_finetune(
    script_path: str,
    confirmed: bool = False,
) -> dict[str, Any]:
    """Runs an approved script strictly inside isolated `~/.pai/finetune_venv` with telemetry logging."""
    if not confirmed:
        return {
            "success": False,
            "needs_confirmation": True,
            "error": "Explicit HITL confirmation required before starting local fine-tuning.",
        }
    venv_py = _get_isolated_venv_python()
    if venv_py is None:
        return {
            "success": False,
            "error": "Isolated '~/.pai/finetune_venv' not found. Exported Colab .ipynb & script are ready to run manually or on Colab GPU.",
        }
    sp = Path(script_path).resolve()
    ft_root = get_finetune_root().resolve()
    if (
        not sp.is_file()
        or os.path.islink(sp)
        or os.path.commonpath([str(sp), str(ft_root)]) != str(ft_root)
    ):
        return {
            "success": False,
            "error": "Training script path must exist inside HUGUR finetune directory.",
        }
    log_path = sp.parent / "train.log"
    log_fh = log_path.open("ab")
    kwargs: dict[str, Any] = {
        "cwd": str(sp.parent),
        "stdin": subprocess.DEVNULL,
        "stdout": log_fh,
        "stderr": subprocess.STDOUT,
    }
    proc = subprocess.Popen([str(venv_py), str(sp)], **no_window_kwargs(kwargs))
    return {
        "success": True,
        "pid": proc.pid,
        "script_path": str(sp),
        "log_path": str(log_path),
        "message": f"Started isolated QLoRA training job (PID {proc.pid}).",
    }
