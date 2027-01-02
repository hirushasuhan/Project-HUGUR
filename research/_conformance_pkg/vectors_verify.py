"""Internal vectors_verify submodule for research/conformance.py."""

from __future__ import annotations

import json
import os
import random
from typing import Any

from research import ed25519_ref  # noqa: E402
from research._conformance_pkg.vectors_core import (
    OUT_DIR,
    ingest_vectors,
    tier_policy_vectors,
    url_policy_vectors,
)
from research.value_codec import (  # noqa: E402
    MAX_COLLECTION_LENGTH,
    MAX_INT64,
    MAX_RECURSION_DEPTH,
    MIN_INT64,
    CodecError,
    decode_value,
    encode_value,
    get_codec_policy,
)
from research.verify_loop import (  # noqa: E402
    extract_example_assertions,
    format_authenticated_verdict_frame,
    verify_verdict_frame,
)


def _build_nested_list_value(depth: int) -> Any:
    val: Any = 1
    for _ in range(depth):
        val = [val]
    return val


def _build_nested_list_envelope(depth: int) -> dict[str, Any]:
    env: dict[str, Any] = {"t": "int", "v": 1}
    for _ in range(depth):
        env = {"t": "list", "v": [env]}
    return env


def verify_loop_vectors() -> dict[str, Any]:
    """
    Generates Phase 2 verify-loop golden vectors from the Python reference implementation:
    - Tagged RPC value codec (`encode_value` / `decode_value` across primitives, special floats,
      bytes, tuples, sets, frozensets, non-string-key dicts, nested collections, tag-forgery dicts,
      depth-32 boundary, and signed 64-bit integer boundaries)
    - Malformed/hostile codec envelopes rejected with `CodecError` (including depth > 32,
      integers outside i64, float with bool payload, extra envelope keys, duplicate dict keys,
      and lists exceeding MAX_COLLECTION_LENGTH)
    - Authenticated verdict framing (`format_authenticated_verdict_frame` / `verify_verdict_frame`)
      covering valid HMAC-SHA256 frames, tampered payloads, forged keys, mismatched nonces,
      multiple injected frames, preempted missing frames, mismatched test IDs, and test_suite_hash_mismatch
    - AST canonical example extraction (`extract_example_assertions`) covering allowed literals
      vs rejected `open()`, `__import__`, attribute chains, comprehensions, lambdas, ellipsis, and inexact floats
    """
    codec_samples: list[tuple[str, Any]] = [
        ("codec_01_bool_true", True),
        ("codec_02_bool_false", False),
        ("codec_03_int_zero", 0),
        ("codec_04_int_negative_large", -987654321012345),
        ("codec_05_float_regular", 3.14159265),
        ("codec_06_float_nan", float("nan")),
        ("codec_07_float_pos_inf", float("inf")),
        ("codec_08_float_neg_inf", float("-inf")),
        ("codec_09_str_unicode", "PAI සිංහල & English"),
        ("codec_10_none", None),
        ("codec_11_bytes", b"\x00\x01\xfe\xffpai-rpc"),
        ("codec_12_list_nested", [1, "two", True, None, [3.5]]),
        ("codec_13_tuple_nested", (1, (2, 3), "four")),
        ("codec_14_set_singleton", {42}),
        ("codec_15_frozenset_singleton", frozenset({"immutable_item"})),
        ("codec_16_dict_tuple_and_int_keys", {(1, 2): "coords", 99: [True, False]}),
        ("codec_17_dict_tag_forgery_attempt", {"t": "tuple", "v": [1, 2, 3]}),
        (
            "codec_18_nested_depth_32_boundary",
            _build_nested_list_value(MAX_RECURSION_DEPTH),
        ),
        ("codec_19_int64_max", MAX_INT64),
        ("codec_20_int64_min", MIN_INT64),
        ("codec_21_float_exponent_set", {1e22, 1e16, 1e-05, 5e-324}),
        ("codec_22_surrogate_escaped_ordering_set", {"\uff5a", "\U0001f680"}),
    ]
    codec_roundtrip_cases = [
        {
            "id": cid,
            "python_type": type(val).__name__,
            "encoded": encode_value(val),
        }
        for cid, val in codec_samples
    ]

    codec_invalid_envelopes: list[tuple[str, Any]] = [
        ("inv_01_not_a_dict", [1, 2, 3]),
        ("inv_02_missing_v_key", {"t": "int"}),
        ("inv_03_unknown_tag", {"t": "custom_object", "v": 123}),
        ("inv_04_int_with_bool_payload", {"t": "int", "v": True}),
        ("inv_05_int_with_str_payload", {"t": "int", "v": "42"}),
        ("inv_06_float_invalid_special_str", {"t": "float", "v": "infinity"}),
        ("inv_07_bytes_invalid_base64", {"t": "bytes", "v": "!!!not_valid_base64!!!"}),
        (
            "inv_08_set_unhashable_list_element",
            {"t": "set", "v": [{"t": "list", "v": []}]},
        ),
        (
            "inv_09_dict_unhashable_list_key",
            {"t": "dict", "v": [[{"t": "list", "v": []}, {"t": "int", "v": 1}]]},
        ),
        (
            "inv_10_nesting_depth_33_exceeded",
            _build_nested_list_envelope(MAX_RECURSION_DEPTH + 1),
        ),
        ("inv_11_int_above_i64_max", {"t": "int", "v": MAX_INT64 + 1}),
        ("inv_12_int_below_i64_min", {"t": "int", "v": MIN_INT64 - 1}),
        ("inv_13_float_with_bool_payload", {"t": "float", "v": True}),
        (
            "inv_14_envelope_with_extra_keys",
            {"t": "int", "v": 42, "extra": "unexpected"},
        ),
        (
            "inv_15_dict_duplicate_keys",
            {
                "t": "dict",
                "v": [
                    [{"t": "str", "v": "dup"}, {"t": "int", "v": 1}],
                    [{"t": "str", "v": "dup"}, {"t": "int", "v": 2}],
                ],
            },
        ),
        (
            "inv_16_very_long_list_exceeding_limit",
            {"t": "list", "v": [{"t": "int", "v": 0}] * (MAX_COLLECTION_LENGTH + 1)},
        ),
        (
            "inv_17_set_duplicate_elements",
            {"t": "set", "v": [{"t": "int", "v": 7}, {"t": "int", "v": 7}]},
        ),
        (
            "inv_18_frozenset_duplicate_numeric_equiv",
            {"t": "frozenset", "v": [{"t": "int", "v": 1}, {"t": "bool", "v": True}]},
        ),
        (
            "inv_19_dict_duplicate_float_int_keys",
            {
                "t": "dict",
                "v": [
                    [{"t": "int", "v": 1}, {"t": "str", "v": "a"}],
                    [{"t": "float", "v": 1.0}, {"t": "str", "v": "b"}],
                ],
            },
        ),
    ]
    codec_invalid_envelope_cases = []
    for cid, env in codec_invalid_envelopes:
        err_raised = False
        try:
            decode_value(env)
        except CodecError:
            err_raised = True
        assert err_raised, f"Expected CodecError for {cid}"
        codec_invalid_envelope_cases.append(
            {
                "id": cid,
                "envelope": env,
                "expected_error": "CodecError",
            }
        )

    nonce = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    hmac_key = "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210"
    wrong_key = "1111111111111111111111111111111111111111111111111111111111111111"
    expected_suite_hash = (
        "aaaa0000111122223333444455556666777788889999aaaabbbbccccddddeeee"
    )
    mutated_suite_hash = (
        "bbbb9999888877776666555544443333222211110000ffffeeeeddddccccbbbb"
    )

    pass_payload = {
        "session_nonce": nonce,
        "status": "PASS",
        "discovered": 2,
        "executed": 2,
        "passed": 2,
        "failed": 0,
        "errors": 0,
        "executed_test_ids": ["test_basic", "test_pai_canonical_examples"],
        "per_test_outcomes": {
            "test_basic": {"status": "PASS"},
            "test_pai_canonical_examples": {"status": "PASS"},
        },
        "failures": [],
        "test_hash": expected_suite_hash,
    }
    fail_payload = {
        "session_nonce": nonce,
        "status": "FAIL",
        "discovered": 2,
        "executed": 2,
        "passed": 1,
        "failed": 1,
        "errors": 0,
        "executed_test_ids": ["test_basic", "test_pai_canonical_examples"],
        "per_test_outcomes": {
            "test_basic": {"status": "PASS"},
            "test_pai_canonical_examples": {
                "status": "FAIL",
                "type": "AssertionError",
                "message": "assert 0 == 5",
            },
        },
        "failures": [
            {
                "test_id": "test_pai_canonical_examples",
                "type": "AssertionError",
                "message": "assert 0 == 5",
            }
        ],
        "test_hash": expected_suite_hash,
    }
    mutated_hash_payload = {
        **pass_payload,
        "test_hash": mutated_suite_hash,
    }

    valid_pass_stdout = format_authenticated_verdict_frame(pass_payload, hmac_key)
    valid_fail_stdout = format_authenticated_verdict_frame(fail_payload, hmac_key)
    forged_no_mac_stdout = (
        "\n---PAI_VERDICT_START---\n"
        + json.dumps(pass_payload, sort_keys=True)
        + "\n---PAI_VERDICT_END---\n"
    )
    forged_wrong_key_stdout = format_authenticated_verdict_frame(
        pass_payload, wrong_key
    )
    tampered_after_sign_stdout = valid_fail_stdout.replace(
        '"status": "FAIL"', '"status": "PASS"'
    )
    wrong_nonce_stdout = format_authenticated_verdict_frame(
        {**pass_payload, "session_nonce": "deadbeef" * 8},
        hmac_key,
    )
    multiple_frames_stdout = valid_pass_stdout + "\n" + valid_pass_stdout
    missing_frame_stdout = "Candidate printed some debug text and exited early\n"
    unparseable_json_stdout = (
        "\n---PAI_VERDICT_START---\n{not valid json\n---PAI_VERDICT_END---\n"
    )
    mutated_hash_stdout = format_authenticated_verdict_frame(
        mutated_hash_payload, hmac_key
    )
    reversed_markers_stdout = (
        "\n---PAI_VERDICT_END---\n"
        + json.dumps(pass_payload, sort_keys=True)
        + "\n---PAI_VERDICT_START---\n"
    )
    duplicate_json_key_stdout = (
        "\n---PAI_VERDICT_START---\n"
        '{"discovered": 2, "errors": 0, "executed": 2, "failed": 0, "passed": 2, "status": "FAIL", "status": "PASS"}'
        "\n---PAI_VERDICT_END---\n"
    )
    non_ascii_mac_stdout = (
        "\n---PAI_VERDICT_START---\n"
        + json.dumps({**pass_payload, "mac": "සිංහල_mac_value"}, sort_keys=True)
        + "\n---PAI_VERDICT_END---\n"
    )
    malformed_field_types_stdout = (
        "\n---PAI_VERDICT_START---\n"
        '{"discovered": "two", "errors": 0, "executed": 2, "failed": 0, "mac": "abcd", "passed": 2, "status": "PASS"}'
        "\n---PAI_VERDICT_END---\n"
    )

    verdict_raw_cases = [
        (
            "vf_01_valid_pass",
            valid_pass_stdout,
            nonce,
            hmac_key,
            ("test_basic", "test_pai_canonical_examples"),
            expected_suite_hash,
            0,
            "ok",
        ),
        (
            "vf_02_valid_fail",
            valid_fail_stdout,
            nonce,
            hmac_key,
            ("test_basic", "test_pai_canonical_examples"),
            expected_suite_hash,
            1,
            "ok",
        ),
        (
            "vf_03_forged_missing_mac",
            forged_no_mac_stdout,
            nonce,
            hmac_key,
            ("test_basic",),
            None,
            0,
            "ok",
        ),
        (
            "vf_04_forged_wrong_hmac_key",
            forged_wrong_key_stdout,
            nonce,
            hmac_key,
            ("test_basic",),
            None,
            0,
            "ok",
        ),
        (
            "vf_05_tampered_status_after_signing",
            tampered_after_sign_stdout,
            nonce,
            hmac_key,
            ("test_basic",),
            None,
            0,
            "ok",
        ),
        (
            "vf_06_mismatched_session_nonce",
            wrong_nonce_stdout,
            nonce,
            hmac_key,
            ("test_basic",),
            None,
            0,
            "ok",
        ),
        (
            "vf_07_multiple_verdict_frames_injected",
            multiple_frames_stdout,
            nonce,
            hmac_key,
            ("test_basic",),
            None,
            0,
            "ok",
        ),
        (
            "vf_08_missing_verdict_frame_preempted",
            missing_frame_stdout,
            nonce,
            hmac_key,
            ("test_basic",),
            None,
            1,
            "ok",
        ),
        (
            "vf_09_unparseable_verdict_json",
            unparseable_json_stdout,
            nonce,
            hmac_key,
            ("test_basic",),
            None,
            0,
            "ok",
        ),
        (
            "vf_10_mismatched_expected_test_ids",
            valid_pass_stdout,
            nonce,
            hmac_key,
            ("test_basic", "test_missing_id"),
            expected_suite_hash,
            0,
            "ok",
        ),
        (
            "vf_11_test_suite_hash_mismatch",
            mutated_hash_stdout,
            nonce,
            hmac_key,
            ("test_basic", "test_pai_canonical_examples"),
            expected_suite_hash,
            0,
            "ok",
        ),
        (
            "vf_12_reversed_verdict_markers",
            reversed_markers_stdout,
            nonce,
            hmac_key,
            ("test_basic",),
            None,
            0,
            "ok",
        ),
        (
            "vf_13_duplicate_json_key_in_verdict",
            duplicate_json_key_stdout,
            nonce,
            hmac_key,
            ("test_basic",),
            None,
            0,
            "ok",
        ),
        (
            "vf_14_non_ascii_mac_in_verdict",
            non_ascii_mac_stdout,
            nonce,
            hmac_key,
            ("test_basic",),
            None,
            0,
            "ok",
        ),
        (
            "vf_15_malformed_verdict_field_types",
            malformed_field_types_stdout,
            nonce,
            hmac_key,
            ("test_basic",),
            None,
            0,
            "ok",
        ),
    ]
    verdict_frame_cases = [
        {
            "id": cid,
            "stdout": out_s,
            "parent_nonce": p_nonce,
            "parent_hmac_key": p_key,
            "expected_test_ids": list(exp_ids),
            "expected_test_hash": exp_hash,
            "exit_code": ex_code,
            "res_status": r_stat,
            "expected": verify_verdict_frame(
                out_s,
                p_nonce,
                p_key,
                expected_test_ids=exp_ids,
                expected_test_hash=exp_hash,
                exit_code=ex_code,
                res_status=r_stat,
            ),
        }
        for cid, out_s, p_nonce, p_key, exp_ids, exp_hash, ex_code, r_stat in verdict_raw_cases
    ]

    example_extraction_inputs = [
        (
            "ex_01_valid_scalar_and_list",
            "solve",
            "Write `solve(items)`.\nExample:\n  solve([1, 2, 3]) -> 6\n  solve([]) -> 0\n",
        ),
        (
            "ex_02_valid_variable_binding",
            "total_cost",
            "Write `total_cost(prices, tax)`.\nExample:\n  p = [10, 20]\n  total_cost(p, 5) -> 35\n",
        ),
        (
            "ex_03_valid_exact_float_tolerance",
            "half",
            "Write `half(x)`.\nExample:\n  half(5) -> 2.5\n",
        ),
        (
            "ex_04_valid_comparison_operators",
            "score",
            "Write `score(s)`.\nExample:\n  score('abc') > 0\n  score('abc') == 3\n",
        ),
        (
            "ex_05_rejected_open_call",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(open('/etc/passwd').read()) -> 1\n",
        ),
        (
            "ex_06_rejected_dunder_import",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(__import__('os').system('id')) -> 0\n",
        ),
        (
            "ex_07_rejected_attribute_chain",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(obj.method()) -> 1\n",
        ),
        (
            "ex_08_rejected_comprehension",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve([i for i in range(5)]) -> 5\n",
        ),
        (
            "ex_09_rejected_lambda",
            "solve",
            "Write `solve(fn)`.\nExample:\n  solve(lambda x: x + 1) -> 2\n",
        ),
        (
            "ex_10_rejected_ellipsis_expectation",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(10) -> ...\n",
        ),
        (
            "ex_11_rejected_inexact_float_and_approx_comment",
            " ratio",
            "Write `ratio(a, b)`.\nExample:\n  ratio(1, 3) -> 0.33333\n  ratio(2, 3) -> 0.67 # approximately\n",
        ),
        (
            "ex_12_int64_boundaries_and_overflow",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(9223372036854775807) -> -9223372036854775808\n  solve(9223372036854775808) -> 0\n  solve(0) -> -9223372036854775809\n",
        ),
        (
            "ex_13_greater_than_neg_paren",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(1) > -(1)\n",
        ),
        (
            "ex_14_trailing_comma",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(1) -> 1,\n",
        ),
        (
            "ex_15_space_before_trailing_comma",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(1) -> 1 ,\n",
        ),
        (
            "ex_16_rb_bytes_literal",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(rb'x') -> 1\n",
        ),
        (
            "ex_17_sinhala_entry_point",
            "සිංහල",
            "def සිංහල(n):\nExample:\n  සිංහල(1) -> 2\n",
        ),
        (
            "ex_18_greater_than_paren_rhs",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(1) > (1)\n",
        ),
        (
            "ex_19_rejected_truncated_hex",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve('\\x4') -> 1\n",
        ),
        (
            "ex_20_rejected_out_of_range_unicode",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve('\\U00110000') -> 1\n",
        ),
        (
            "ex_21_rejected_named_escape",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve('\\N{SPACE}') -> 1\n",
        ),
        (
            "ex_22_rejected_nul_escape",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve('\\0') -> 1\n  solve('\\x00') -> 1\n",
        ),
        (
            "ex_23_rejected_fullwidth_identifier",
            "",
            "def \uff4fpen(n):\nExample:\n  \uff4fpen(1) -> 2\n",
        ),
        (
            "ex_24_rejected_compat_identifier",
            "",
            "def solve\u00b2(n):\nExample:\n  solve\u00b2(1) -> 2\n",
        ),
        (
            "ex_25_rejected_raw_control_char",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve('\x01') -> 1\n",
        ),
        (
            "ex_26_rejected_lone_surrogate_escape",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve('\\ud800') -> 1\n",
        ),
        (
            "ex_27_tuple_equality_operands",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve((1, 2)) == (1, 2)\n",
        ),
        (
            "ex_28_rejected_tuple_ordering",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve((1, 2)) > (1, 2)\n",
        ),
        (
            "ex_29_rejected_empty_tuple_ordering",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(1) >= ()\n",
        ),
        (
            "ex_30_rejected_single_tuple_ordering",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(1) < (1,)\n",
        ),
        (
            "ex_31_rejected_list_ordering",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(1) >= []\n",
        ),
        (
            "ex_32_rejected_dict_ordering",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(1) < {}\n",
        ),
        (
            "ex_33_rejected_string_ordering",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(1) >= 'a'\n",
        ),
        (
            "ex_34_rejected_none_ordering",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(1) < None\n",
        ),
        (
            "ex_35_rejected_bytes_ordering",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(1) >= b'x'\n",
        ),
        (
            "ex_36_double_trailing_comma",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(1) -> 1,,\n",
        ),
        (
            "ex_37_rejected_int64_overflow_ordering",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(1) < 9223372036854775808\n",
        ),
        (
            "ex_38_rejected_int64_underflow_ordering",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(1) > -9223372036854775809\n",
        ),
        (
            "ex_39_rejected_30_digit_int_ordering",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(1) < 123456789012345678901234567890\n",
        ),
        (
            "ex_40_rejected_inf_float_pos_ordering",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(1) < 1e999\n",
        ),
        (
            "ex_41_rejected_inf_float_neg_ordering",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(1) > -1e999\n",
        ),
        (
            "ex_42_accepted_max_int64_ordering",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(1) <= 9223372036854775807\n",
        ),
        (
            "ex_43_accepted_min_int64_ordering",
            "solve",
            "Write `solve(x)`.\nExample:\n  solve(1) >= -9223372036854775808\n",
        ),
    ]
    canonical_example_extraction_cases = [
        {
            "id": cid,
            "entry_point": ep.strip(),
            "prompt": prmpt,
            "expected_statements": extract_example_assertions(
                prmpt, entry_point=ep.strip()
            ),
        }
        for cid, ep, prmpt in example_extraction_inputs
    ]

    return {
        "schema_version": 1,
        "codec_policy": get_codec_policy(),
        "codec_roundtrip_cases": codec_roundtrip_cases,
        "codec_invalid_envelope_cases": codec_invalid_envelope_cases,
        "verdict_frame_cases": verdict_frame_cases,
        "canonical_example_extraction_cases": canonical_example_extraction_cases,
    }


def ed25519_vectors() -> dict[str, Any]:
    """
    Deterministic, offline generator for Ed25519 verification conformance vectors
    (RFC 8032 section 6 semantics via research/ed25519_ref.py).

    Produces 176 test cases:
      - 2 RFC 8032 official test vectors (empty and 1-byte message)
      - 128 deterministic known-answer vectors across 26 message length boundaries (0..4096 B)
      - 16 tampered-message and 16 malleated-scalar (s + L) negative controls
      - 14 RFC 8032 canonical/small-order/scalar-boundary edge cases
    """
    cases: list[dict[str, Any]] = []

    # 1. RFC 8032 test vectors 1 & 2 (derived offline via ed25519_ref)
    rfc_specs = [
        (
            "rfc8032_vec_1",
            bytes.fromhex(
                "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"
            ),
            b"",
            "RFC 8032 vector 1 (empty message)",
        ),
        (
            "rfc8032_vec_2",
            bytes.fromhex(
                "4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb"
            ),
            b"\x72",
            "RFC 8032 vector 2 (1-byte message)",
        ),
    ]
    for cid, seed, msg, comment in rfc_specs:
        pk = ed25519_ref.secret_to_public(seed)
        sig = ed25519_ref.sign(seed, msg)
        expected = ed25519_ref.verify(pk, msg, sig)
        assert expected is True, f"{cid} must verify True"
        cases.append(
            {
                "id": cid,
                "public_key_hex": pk.hex(),
                "message_hex": msg.hex(),
                "signature_hex": sig.hex(),
                "expected": expected,
                "comment": comment,
            }
        )

    # 2. 128 deterministic known-answer vectors across SHA-512 block boundaries
    rng = random.Random(20260414)
    msg_lengths = (
        0,
        1,
        2,
        3,
        4,
        8,
        16,
        31,
        32,
        33,
        63,
        64,
        65,
        127,
        128,
        129,
        255,
        256,
        511,
        512,
        513,
        1023,
        1024,
        1025,
        2048,
        4096,
    )
    known_answer_raw: list[tuple[bytes, bytes, bytes]] = []
    for idx in range(1, 129):
        mlen = msg_lengths[(idx - 1) % len(msg_lengths)]
        seed = rng.randbytes(32)
        msg = rng.randbytes(mlen)
        pk = ed25519_ref.secret_to_public(seed)
        sig = ed25519_ref.sign(seed, msg)
        expected = ed25519_ref.verify(pk, msg, sig)
        assert expected is True, f"known_answer_{idx:03d} must verify True"
        known_answer_raw.append((pk, msg, sig))
        cases.append(
            {
                "id": f"known_answer_{idx:03d}_len_{mlen}",
                "public_key_hex": pk.hex(),
                "message_hex": msg.hex(),
                "signature_hex": sig.hex(),
                "expected": expected,
                "comment": f"Deterministic known-answer test {idx} with {mlen}-byte message",
            }
        )

    # 3. 16 tampered-message + 16 malleated-scalar (s + L) negative controls
    for idx in range(16):
        pk, msg, sig = known_answer_raw[idx]
        tampered_msg = b"tamper" if len(msg) == 0 else msg + b"!"
        tampered_ok = ed25519_ref.verify(pk, tampered_msg, sig)
        assert tampered_ok is False, f"tampered_msg_{idx + 1:02d} must verify False"
        cases.append(
            {
                "id": f"tampered_msg_{idx + 1:02d}",
                "public_key_hex": pk.hex(),
                "message_hex": tampered_msg.hex(),
                "signature_hex": sig.hex(),
                "expected": tampered_ok,
                "comment": "Tampered message",
            }
        )

        s_val = int.from_bytes(sig[32:], "little")
        s_malleated = (s_val + ed25519_ref.q) % (1 << 256)
        malleated_sig = sig[:32] + s_malleated.to_bytes(32, "little")
        malleated_ok = ed25519_ref.verify(pk, msg, malleated_sig)
        assert malleated_ok is False, (
            f"malleated_scalar_s_plus_L_{idx + 1:02d} must verify False"
        )
        cases.append(
            {
                "id": f"malleated_scalar_s_plus_L_{idx + 1:02d}",
                "public_key_hex": pk.hex(),
                "message_hex": msg.hex(),
                "signature_hex": malleated_sig.hex(),
                "expected": malleated_ok,
                "comment": "Malleated signature with s + L",
            }
        )

    # 4. 14 RFC 8032 canonical, small-order, and scalar-boundary edge cases
    vec1_pk_hex = cases[0]["public_key_hex"]
    edge_msg_hex = b"edge_test".hex()
    zero_32 = "00" * 32
    zero_64 = "00" * 64
    identity_hex = "01" + "00" * 31
    order2_hex = "ec" + "ff" * 30 + "7f"
    l_minus_1_hex = (ed25519_ref.q - 1).to_bytes(32, "little").hex()
    l_hex = ed25519_ref.q.to_bytes(32, "little").hex()
    l_plus_1_hex = (ed25519_ref.q + 1).to_bytes(32, "little").hex()
    max_u256_hex = "ff" * 32

    edge_specs = [
        (
            "edge_01_identity_point_pk",
            identity_hex,
            edge_msg_hex,
            zero_64,
            False,
            "Identity point public key with dummy signature",
        ),
        (
            "edge_02_order2_point_pk",
            order2_hex,
            edge_msg_hex,
            zero_64,
            False,
            "Order-2 point public key",
        ),
        (
            "edge_03_non_canonical_y_equals_p",
            "ed" + "ff" * 30 + "7f",
            edge_msg_hex,
            zero_64,
            False,
            "Non-canonical public key y = p (RFC 8032 requires rejection)",
        ),
        (
            "edge_04_non_canonical_y_equals_p_plus_1",
            "ee" + "ff" * 30 + "7f",
            edge_msg_hex,
            zero_64,
            False,
            "Non-canonical public key y = p + 1",
        ),
        (
            "edge_05_non_canonical_y_max_u256",
            max_u256_hex,
            edge_msg_hex,
            zero_64,
            False,
            "Non-canonical public key y = 2^256 - 1",
        ),
        (
            "edge_06_non_canonical_x0_sign_bit",
            "01" + "00" * 30 + "80",
            edge_msg_hex,
            zero_64,
            False,
            "Non-canonical x=0 encoding with sign bit set",
        ),
        (
            "edge_07_scalar_s_zero",
            vec1_pk_hex,
            edge_msg_hex,
            zero_64,
            False,
            "Scalar s = 0",
        ),
        (
            "edge_08_scalar_s_L_minus_1",
            vec1_pk_hex,
            edge_msg_hex,
            zero_32 + l_minus_1_hex,
            False,
            "Scalar s = L - 1",
        ),
        (
            "edge_09_scalar_s_L_rejected",
            vec1_pk_hex,
            edge_msg_hex,
            zero_32 + l_hex,
            False,
            "Scalar s = L (malleated, rejected)",
        ),
        (
            "edge_10_scalar_s_L_plus_1_rejected",
            vec1_pk_hex,
            edge_msg_hex,
            zero_32 + l_plus_1_hex,
            False,
            "Scalar s = L + 1 (rejected)",
        ),
        (
            "edge_11_scalar_s_max_u256_rejected",
            vec1_pk_hex,
            edge_msg_hex,
            zero_32 + max_u256_hex,
            False,
            "Scalar s = 2^256 - 1 (rejected)",
        ),
        (
            "edge_12_identity_key_R_identity_s_zero",
            identity_hex,
            edge_msg_hex,
            identity_hex + zero_32,
            True,
            "Raw signature verification returns true for identity public key with R=identity, s=0 across OpenSSL, Python, and Rust. Trust roots reject small-order keys at config load.",
        ),
        (
            "edge_13_identity_key_tampered_sig_rejected",
            identity_hex,
            edge_msg_hex,
            identity_hex + "01" + "00" * 31,
            False,
            "Identity public key with s=1 fails raw verification.",
        ),
        (
            "edge_14_order2_key_R_order2_s_zero",
            order2_hex,
            b"hello".hex(),
            order2_hex + zero_32,
            True,
            "Order-2 public key with R=order-2, s=0 verifies under raw arithmetic when h is even. Trust roots reject small-order keys at config load.",
        ),
    ]
    for cid, pk_hex, msg_hex, sig_hex, expected_flag, comment in edge_specs:
        got = ed25519_ref.verify(
            bytes.fromhex(pk_hex),
            bytes.fromhex(msg_hex),
            bytes.fromhex(sig_hex),
        )
        assert got is expected_flag, f"{cid}: expected {expected_flag}, got {got}"
        cases.append(
            {
                "id": cid,
                "public_key_hex": pk_hex,
                "message_hex": msg_hex,
                "signature_hex": sig_hex,
                "expected": got,
                "comment": comment,
            }
        )

    return {
        "schema_version": 1,
        "cases": cases,
        "total_cases": len(cases),
    }


def write_vectors(directory: str = OUT_DIR) -> None:
    os.makedirs(directory, exist_ok=True)
    vector_sets = (
        ("tier_policy_vectors.json", tier_policy_vectors()),
        ("url_policy_vectors.json", url_policy_vectors()),
        ("ingest_vectors.json", ingest_vectors()),
        ("verify_loop_vectors.json", verify_loop_vectors()),
        ("ed25519_vectors.json", ed25519_vectors()),
    )
    for name, data in vector_sets:
        with open(
            os.path.join(directory, name), "w", encoding="utf-8", newline="\n"
        ) as f:
            json.dump(data, f, indent=1, sort_keys=True, allow_nan=False)
            f.write("\n")
