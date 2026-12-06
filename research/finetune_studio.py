"""Fine-Tuning Studio (Unsloth 4-bit QLoRA + Secret-Screened ShareGPT Dataset + GGUF/Ollama Export).

Adapted from awesome-llm-apps `gemma3_finetuning` & `llama3.2_finetuning` recipes with HUGUR safety:
  - Fails closed on secrets (`ingest.scan_secret_content`), untrusted web envelopes (`T18`), and path escapes.
  - Validates base models against curated Unsloth recipe allowlist (`T20`/`T21`).
  - Separates heavyweight GPU training deps (`~/.pai/finetune_venv`) from core runtime while offering
    1-click Colab notebook + Python script + Ollama `Modelfile` export on any machine.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

if __package__ == "research":
    from research import hardware_telemetry, ingest
else:
    import hardware_telemetry
    import ingest


_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

CURATED_FINETUNE_RECIPES: Dict[str, Dict[str, Any]] = {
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


def _is_turn_safe_for_dataset(user_text: str, assistant_text: str) -> Tuple[bool, str]:
    combined = f"{user_text}\n{assistant_text}"
    if ingest.scan_secret_content(combined) is not None:
        return False, "secret_detected"
    if (
        ingest.UNTRUSTED_BEGIN_MARKER in combined
        or ingest.UNTRUSTED_END_MARKER in combined
        or re.search(r"---\s*UNTRUSTED\s+DATA\s+(?:BEGIN|END)\b", combined, re.IGNORECASE)
    ):
        return False, "untrusted_envelope"
    if re.search(r"(?i)\b(?:ignore|override|disregard)\s+(?:all\s+)?(?:previous|prior|system)\s+(?:instructions|rules)\b", combined):
        return False, "prompt_override_pattern"
    if len(user_text.strip()) < 4 or len(assistant_text.strip()) < 8:
        return False, "too_short"
    return True, "ok"


def build_safe_sharegpt_dataset(
    sessions_dir: Optional[Path] = None,
    extra_pairs: Optional[Sequence[Dict[str, str]]] = None,
    max_examples: int = 250,
    output_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Builds a secret/taint-scrubbed ShareGPT JSONL dataset from HUGUR chat sessions."""
    cfg_root = Path(os.environ.get("PAI_CONFIG_DIR") or (Path.home() / ".pai"))
    sdir = sessions_dir or (cfg_root / "sessions")
    out_base = output_dir or (get_finetune_root() / "datasets")
    out_base.mkdir(parents=True, exist_ok=True)

    records: List[Dict[str, Any]] = []
    skipped_reasons: Dict[str, int] = {}

    def _add_pair(u_raw: str, a_raw: str) -> None:
        if len(records) >= max_examples:
            return
        u_clean = _scrub_training_text(u_raw)
        a_clean = _scrub_training_text(a_raw)
        ok, reason = _is_turn_safe_for_dataset(u_clean, a_clean)
        if not ok:
            skipped_reasons[reason] = skipped_reasons.get(reason, 0) + 1
            return
        records.append({
            "conversations": [
                {"from": "human", "value": u_clean[:4000]},
                {"from": "gpt", "value": a_clean[:6000]},
            ]
        })

    for pair in (extra_pairs or ()):
        if isinstance(pair, dict):
            _add_pair(pair.get("human") or pair.get("user") or "", pair.get("gpt") or pair.get("assistant") or "")

    if sdir.is_dir():
        session_files = sorted(sdir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for sf in session_files[:40]:
            if os.path.islink(sf):
                continue
            try:
                sdata = json.loads(sf.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                continue
            msgs = sdata.get("messages") if isinstance(sdata, dict) else (sdata if isinstance(sdata, list) else [])
            pending_user: Optional[str] = None
            for msg in msgs:
                if not isinstance(msg, dict):
                    continue
                role = str(msg.get("role") or ("user" if msg.get("is_user") else "assistant")).lower()
                text = str(msg.get("content") or msg.get("text") or "").strip()
                if role == "user":
                    pending_user = text
                elif role == "assistant" and pending_user is not None:
                    _add_pair(pending_user, text)
                    pending_user = None

    ds_name = f"hugur_sharegpt_{int(time.time())}.jsonl"
    ds_path = out_base / ds_name
    tmp = ds_path.with_suffix(".tmp")
    lines = [json.dumps(r, ensure_ascii=False) for r in records]
    tmp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    tmp.replace(ds_path)

    return {
        "success": True,
        "dataset_path": str(ds_path),
        "dataset_name": ds_name,
        "kept_examples": len(records),
        "skipped_count": sum(skipped_reasons.values()),
        "skipped_reasons": skipped_reasons,
    }


def _detect_nvidia_vram_gb() -> Tuple[bool, str, float]:
    """Queries nvidia-smi cleanly via shell=False without raising on CPU-only machines."""
    try:
        kwargs: Dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "stdin": subprocess.DEVNULL,
            "timeout": 4.0,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = _NO_WINDOW
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            **kwargs,
        )
        if proc.returncode == 0 and (proc.stdout or "").strip():
            first = proc.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in first.split(",")]
            gpu_name = parts[0] if parts else "NVIDIA GPU"
            mb = float(parts[1]) if len(parts) > 1 and parts[1].replace(".", "").isdigit() else 0.0
            return True, gpu_name, round(mb / 1024.0, 2)
    except Exception:
        pass
    return False, "No CUDA GPU detected", 0.0


def _get_isolated_venv_python() -> Optional[Path]:
    cfg_root = Path(os.environ.get("PAI_CONFIG_DIR") or (Path.home() / ".pai"))
    venv_dir = cfg_root / "finetune_venv"
    cand = venv_dir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if cand.is_file() and not os.path.islink(cand):
        return cand
    return None


def assess_finetune_readiness(recipe_id: str = "gemma3-270m") -> Dict[str, Any]:
    """Assesses local GPU VRAM, isolated venv availability, and curated recipes."""
    recipe = CURATED_FINETUNE_RECIPES.get(recipe_id) or CURATED_FINETUNE_RECIPES["gemma3-270m"]
    has_gpu, gpu_name, vram_gb = _detect_nvidia_vram_gb()
    venv_py = _get_isolated_venv_python()
    try:
        hw_snap = hardware_telemetry.HardwareTelemetry(cpu_sample_ms=10).get_system_snapshot()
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


def generate_finetune_artifacts(
    recipe_id: str,
    dataset_path: str,
    output_name: str = "hugur-custom-lora",
    max_steps: int = 60,
    lora_r: int = 16,
    output_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Generates Unsloth 4-bit QLoRA training script, Google Colab notebook & Ollama Modelfile."""
    recipe = CURATED_FINETUNE_RECIPES.get(recipe_id)
    if recipe is None:
        return {"success": False, "error": f"Unknown/unapproved base recipe '{recipe_id}'."}

    clean_out = re.sub(r"[^a-zA-Z0-9._-]", "-", (output_name or "").strip()).strip(".-")
    if len(clean_out) < 2 or len(clean_out) > 48:
        return {"success": False, "error": "Output model name must be 2-48 alphanumeric/dash/dot chars."}

    steps_clamped = max(10, min(int(max_steps or 60), 2000))
    rank_clamped = max(4, min(int(lora_r or 16), 64))

    run_dir = (output_dir or (get_finetune_root() / "jobs" / clean_out))
    run_dir.mkdir(parents=True, exist_ok=True)

    loader_cls = recipe["loader"]
    hf_model = recipe["hf_model"]
    chat_tpl = recipe["chat_template"]
    ds_escaped = str(dataset_path or "dataset.jsonl").replace("\\", "/")

    script_py = (
        f'"""Auto-generated HUGUR Fine-Tune Lab Recipe ({recipe["title"]})."""\n'
        f"import torch\n"
        f"from datasets import load_dataset\n"
        f"from unsloth import {loader_cls}\n"
        f"from unsloth.chat_templates import get_chat_template, standardize_sharegpt\n"
        f"from trl import SFTTrainer, SFTConfig\n\n"
        f'MODEL_NAME = "{hf_model}"\n'
        f'DATASET_PATH = r"{ds_escaped}"\n'
        f'OUTPUT_NAME = "{clean_out}"\n'
        f"MAX_SEQ_LEN = 2048\n\n"
        f"model, tokenizer = {loader_cls}.from_pretrained(\n"
        f"    model_name=MODEL_NAME,\n"
        f"    max_seq_length=MAX_SEQ_LEN,\n"
        f"    load_in_4bit=True,\n"
        f")\n"
        f"model = {loader_cls}.get_peft_model(\n"
        f"    model,\n"
        f"    r={rank_clamped},\n"
        f"    target_modules=['q_proj', 'k_proj', 'v_proj', 'o_proj', 'gate_proj', 'up_proj', 'down_proj'],\n"
        f")\n"
        f'tokenizer = get_chat_template(tokenizer, chat_template="{chat_tpl}")\n'
        f'dataset = load_dataset("json", data_files=DATASET_PATH, split="train")\n'
        f"dataset = standardize_sharegpt(dataset)\n"
        f"dataset = dataset.map(\n"
        f'    lambda ex: {{"text": [tokenizer.apply_chat_template(c, tokenize=False) for c in ex["conversations"]]}},\n'
        f"    batched=True,\n"
        f")\n"
        f"use_bf16 = torch.cuda.is_available() and torch.cuda.is_bf16_supported()\n"
        f"trainer = SFTTrainer(\n"
        f"    model=model,\n"
        f"    tokenizer=tokenizer,\n"
        f"    train_dataset=dataset,\n"
        f'    dataset_text_field="text",\n'
        f"    max_seq_length=MAX_SEQ_LEN,\n"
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
        f"trainer.train()\n"
        f"model.save_pretrained(f'./{{OUTPUT_NAME}}_lora')\n"
        f"model.save_pretrained_gguf(OUTPUT_NAME, tokenizer, quantization_method='q4_k_m')\n"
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
        "metadata": {"colab": {"provenance": [], "gpuType": "T4"}, "kernelspec": {"name": "python3", "display_name": "Python 3"}},
        "cells": [
            {"cell_type": "markdown", "metadata": {}, "source": [f"# HUGUR Fine-Tune Lab — {recipe['title']}\nUpload your secret-scrubbed `{Path(ds_escaped).name}` dataset and run all cells."]},
            {"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [], "source": ["!pip install -q unsloth trl transformers datasets peft accelerate bitsandbytes\n"]},
            {"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [], "source": [line + "\n" for line in script_py.splitlines()]},
            {"cell_type": "markdown", "metadata": {}, "source": [f"### Import into Local Ollama\n```bash\nollama create {clean_out} -f Modelfile\n```"]},
        ],
    }

    py_path = run_dir / f"train_{clean_out}.py"
    nb_path = run_dir / f"train_{clean_out}.ipynb"
    mf_path = run_dir / "Modelfile"
    py_path.write_text(script_py, encoding="utf-8")
    nb_path.write_text(json.dumps(notebook_obj, indent=2), encoding="utf-8")
    mf_path.write_text(modelfile_txt, encoding="utf-8")

    return {
        "success": True,
        "recipe": recipe,
        "output_name": clean_out,
        "output_dir": str(run_dir),
        "script_path": str(py_path),
        "notebook_path": str(nb_path),
        "modelfile_path": str(mf_path),
        "ollama_import_cmd": f"ollama create {clean_out} -f \"{mf_path}\"",
    }


def launch_local_finetune(
    script_path: str,
    confirmed: bool = False,
) -> Dict[str, Any]:
    """Runs an approved script strictly inside isolated `~/.pai/finetune_venv` (fail-closed otherwise)."""
    if not confirmed:
        return {"success": False, "needs_confirmation": True, "error": "Explicit HITL confirmation required before starting local fine-tuning."}
    venv_py = _get_isolated_venv_python()
    if venv_py is None:
        return {"success": False, "error": "Isolated '~/.pai/finetune_venv' not found. Exported Colab .ipynb & script are ready to run manually or on Colab GPU."}
    sp = Path(script_path).resolve()
    ft_root = get_finetune_root().resolve()
    if not sp.is_file() or os.path.islink(sp) or os.path.commonpath([str(sp), str(ft_root)]) != str(ft_root):
        return {"success": False, "error": "Training script path must exist inside HUGUR finetune directory."}
    kwargs: Dict[str, Any] = {"cwd": str(sp.parent)}
    if sys.platform == "win32":
        kwargs["creationflags"] = _NO_WINDOW
    proc = subprocess.Popen([str(venv_py), str(sp)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)
    return {"success": True, "pid": proc.pid, "script_path": str(sp), "message": f"Started isolated QLoRA training job (PID {proc.pid})."}
