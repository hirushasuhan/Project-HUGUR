"""Unit tests for research/model_family_spec.py."""

from __future__ import annotations

import dataclasses
import unittest

try:
    import _bootstrap  # noqa: F401
except ImportError:
    from research.tests import _bootstrap  # noqa: F401

from research import model_family_spec as mfs


class TestModelFamilySpec(unittest.TestCase):
    def test_registry_invariants_and_unique_keys(self) -> None:
        keys = [spec.key for spec in mfs.ALL_FAMILY_SPECS]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(
            set(keys), {"gemma4", "gemma3", "gpt_oss", "phi4", "llama3", "qwen3"}
        )
        for spec in mfs.ALL_FAMILY_SPECS:
            self.assertTrue(spec.patterns, f"{spec.key} must declare patterns")
            self.assertTrue(spec.chat_template)
            self.assertTrue(spec.instruction_part)
            self.assertTrue(spec.response_part)
            self.assertTrue(spec.lora_target_modules)

    def test_family_spec_is_frozen_and_serializes_to_dict(self) -> None:
        with self.assertRaises(dataclasses.FrozenInstanceError):
            mfs.QWEN3.packing = False  # type: ignore[misc]

        as_dict = mfs.GEMMA4.to_dict()
        self.assertEqual(as_dict["key"], "gemma4")
        self.assertFalse(as_dict["packing"])
        self.assertTrue(as_dict["natively_multimodal"])
        self.assertEqual(as_dict["use_gradient_checkpointing"], "False")
        self.assertEqual(
            as_dict["force_mask_pairs"], (("<|tool_response>", "<tool_response|>"),)
        )

    def test_match_family_spec_covers_all_registered_families(self) -> None:
        cases = [
            ("google/gemma-4-27b-it", mfs.GEMMA4),
            ("unsloth/Gemma4-12B", mfs.GEMMA4),
            ("google/gemma-3-12b-it", mfs.GEMMA3),
            ("gemma3:4b", mfs.GEMMA3),
            ("openai/gpt-oss-20b", mfs.GPT_OSS),
            ("microsoft/Phi-4-mini-instruct", mfs.PHI4),
            ("phi4:14b", mfs.PHI4),
            ("meta-llama/Llama-3.1-8B-Instruct", mfs.LLAMA3),
            ("llama3:8b", mfs.LLAMA3),
            ("Qwen/Qwen3-8B", mfs.QWEN3),
            ("qwen-2.5-coder:7b", mfs.QWEN3),
            ("prism-ml/Bonsai-8B-gguf", mfs.QWEN3),
        ]
        for model_id, expected in cases:
            with self.subTest(model_id=model_id):
                self.assertEqual(mfs.match_family_spec(model_id), expected)

    def test_match_family_spec_falls_back_to_qwen3_on_unknown_or_empty(self) -> None:
        self.assertEqual(mfs.match_family_spec(""), mfs.QWEN3)
        self.assertEqual(mfs.match_family_spec("unknown-custom-model-v9"), mfs.QWEN3)

    def test_gemma4_precedence_and_tool_response_force_mask(self) -> None:
        spec = mfs.match_family_spec("custom-gemma4-gemma3-merge")
        self.assertEqual(spec, mfs.GEMMA4)
        self.assertEqual(mfs.GPT_OSS.reasoning_parser, "openai_gptoss")
        self.assertEqual(
            mfs.GPT_OSS.force_mask_pairs, (("<|start|>functions.", "<|end|>"),)
        )


if __name__ == "__main__":
    unittest.main()
