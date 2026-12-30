import json
import math
import os
import unittest

try:
    import _bootstrap  # noqa: E402, F401
except ImportError:
    from research.tests import _bootstrap  # noqa: E402, F401
from research import conformance, ed25519_ref
from research.hardware_telemetry import HardwareTelemetry
from research.ingest import (
    defang_envelope_markers,
    get_ingest_limits,
    is_junk_dir,
    is_secret_file,
    sanitize_header,
    sanitize_terminal_output,
    sanitize_text_content,
    scan_secret_content,
    wrap_untrusted_envelope,
)
from research.net_guard import UrlRejected, validate_url
from research.value_codec import (
    CodecError,
    decode_envelope_json,
    decode_value,
    encode_value,
    get_codec_policy,
)
from research.verify_loop import extract_example_assertions, verify_verdict_frame

DIR = conformance.OUT_DIR


def load(name):
    with open(os.path.join(DIR, name), encoding="utf-8") as f:
        return json.load(f)


class Vectors(unittest.TestCase):
    def test_tier_vectors_match_the_code(self):
        t = HardwareTelemetry(cpu_sample_ms=0)
        vectors = load("tier_policy_vectors.json")
        self.assertGreaterEqual(len(vectors), 217)
        saw_non_finite = False
        saw_zero_cores = False
        for v in vectors:
            i, e = v["input"], v["expected"]
            t.cpu_count = i["cpu_cores"]
            if i["cpu_cores"] == 0:
                saw_zero_cores = True
            avail = conformance.decode_tier_float(i["avail_ram_mb"])
            load_pct = conformance.decode_tier_float(i["memory_load_pct"])
            cpu_pct = conformance.decode_tier_float(i["cpu_load_pct"])
            bat = i["battery"]
            if bat is not None:
                bat = {
                    "percent": conformance.decode_tier_float(bat.get("percent")),
                    "on_ac": bat.get("on_ac"),
                }
            if any(
                isinstance(x, float) and not math.isfinite(x)
                for x in (
                    avail,
                    load_pct,
                    cpu_pct,
                    bat["percent"] if bat is not None else None,
                )
            ):
                saw_non_finite = True
            b = t._calculate_budget(avail, load_pct, cpu_pct, bat)
            got = {
                "compute_tier": b.compute_tier,
                "max_context_bytes": b.max_context_bytes,
                "allow_speculation": b.allow_speculation,
                "thread_pool_limit": b.thread_pool_limit,
                "reasons": b.reasons,
            }
            self.assertEqual(got, e, i)
        self.assertTrue(
            saw_non_finite,
            "tier_policy_vectors.json must include non-finite telemetry negative controls",
        )
        self.assertTrue(
            saw_zero_cores,
            "tier_policy_vectors.json must include cpu_cores == 0 negative controls",
        )

    def test_url_vectors_match_the_code(self):
        for v in load("url_policy_vectors.json"):
            self.assertEqual(
                conformance.evaluate_url(v["url"]), v["expected"], v["url"]
            )

    def test_ingest_vectors_match_the_code(self):
        vec = load("ingest_vectors.json")
        self.assertEqual(vec["limits"], get_ingest_limits())
        for c in vec["secret_file_cases"]:
            self.assertEqual(is_secret_file(c["path"]), c["expected"], c["path"])
        for c in vec["junk_dir_cases"]:
            self.assertEqual(is_junk_dir(c["dirname"]), c["expected"], c["dirname"])
        for c in vec["secret_content_cases"]:
            joined_text = "".join(c["text_parts"])
            self.assertEqual(
                scan_secret_content(joined_text, file_path=c["file_path"]),
                c["expected"],
                c["id"],
            )
            # Ensure individual stored pieces do not trigger secret scanners at rest
            for part in c["text_parts"]:
                self.assertIsNone(
                    scan_secret_content(part, file_path=c["file_path"]),
                    f"Piecewise fragment in {c['id']} triggered secret scanner at rest: {part!r}",
                )
        for c in vec["sanitize_terminal_cases"]:
            self.assertEqual(
                sanitize_terminal_output(c["input"]), c["expected"], c["id"]
            )
        for c in vec["sanitize_text_cases"]:
            self.assertEqual(
                sanitize_text_content(
                    c["raw_utf8"].encode("utf-8"), max_line_length=c["max_line_length"]
                ),
                c["expected"],
                c["id"],
            )
        for c in vec["sanitize_header_cases"]:
            self.assertEqual(sanitize_header(c["header"]), c["expected"], c["id"])
        for c in vec["envelope_cases"]:
            self.assertEqual(
                defang_envelope_markers(c["content"], nonce=c["nonce"]),
                c["expected_defanged"],
                c["id"],
            )
            self.assertEqual(
                wrap_untrusted_envelope(
                    c["content"], header=c["header"], nonce=c["nonce"]
                ),
                c["expected_envelope"],
                c["id"],
            )

        # Verify that neither ingest_vectors.json nor conformance.py triggers scan_secret_content at rest
        with open(os.path.join(DIR, "ingest_vectors.json"), encoding="utf-8") as f:
            raw_json = f.read()
        self.assertIsNone(
            scan_secret_content(
                raw_json, file_path="research/conformance/ingest_vectors.json"
            ),
            "ingest_vectors.json must not contain contiguous secret-shaped literals at rest",
        )
        with open(conformance.__file__, encoding="utf-8") as f:
            raw_py = f.read()
        self.assertIsNone(
            scan_secret_content(raw_py, file_path="research/conformance.py"),
            "conformance.py must not contain contiguous secret-shaped literals at rest",
        )
        core_src_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "..",
            "core",
            "src",
        )
        core_src_abs = os.path.abspath(core_src_dir)
        rust_files = []
        for walk_root, _dirs, files in os.walk(core_src_abs):
            for fname in sorted(files):
                if fname.endswith(".rs"):
                    rust_files.append(os.path.join(walk_root, fname))
        rust_files.sort()
        self.assertTrue(rust_files, "Expected Rust source files under core/src/")
        for rust_path in rust_files:
            rel_path = os.path.relpath(rust_path, core_src_abs).replace("\\", "/")
            with open(rust_path, encoding="utf-8") as f:
                raw_rs = f.read()
            self.assertIsNone(
                scan_secret_content(raw_rs, file_path=f"core/src/{rel_path}"),
                f"core/src/{rel_path} must not contain contiguous secret-shaped literals at rest",
            )
        test_ingest_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "test_ingest.py",
        )
        with open(test_ingest_path, encoding="utf-8") as f:
            raw_test_ingest = f.read()
        self.assertIsNone(
            scan_secret_content(
                raw_test_ingest, file_path="research/tests/test_ingest.py"
            ),
            "test_ingest.py must not contain contiguous secret-shaped literals at rest",
        )
        test_diff_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "test_ingest_differential.py",
        )
        with open(test_diff_path, encoding="utf-8") as f:
            raw_test_diff = f.read()
        self.assertIsNone(
            scan_secret_content(
                raw_test_diff, file_path="research/tests/test_ingest_differential.py"
            ),
            "test_ingest_differential.py must not contain contiguous secret-shaped literals at rest",
        )

    def test_verify_loop_vectors_match_the_code(self):
        vec = load("verify_loop_vectors.json")
        self.assertEqual(vec["codec_policy"], get_codec_policy())
        for c in vec["codec_roundtrip_cases"]:
            decoded = decode_value(c["encoded"])
            self.assertEqual(type(decoded).__name__, c["python_type"], c["id"])
            re_encoded = encode_value(decoded)
            self.assertEqual(re_encoded, c["encoded"], c["id"])
            decoded_from_json = decode_envelope_json(json.dumps(c["encoded"]))
            self.assertEqual(encode_value(decoded_from_json), c["encoded"], c["id"])
            if isinstance(decoded, float) and math.isnan(decoded):
                self.assertEqual(c["encoded"]["v"], "nan")
        for c in vec["codec_invalid_envelope_cases"]:
            with self.assertRaises(CodecError, msg=c["id"]):
                decode_value(c["envelope"])
        for c in vec["verdict_frame_cases"]:
            got = verify_verdict_frame(
                c["stdout"],
                c["parent_nonce"],
                c["parent_hmac_key"],
                expected_test_ids=tuple(c["expected_test_ids"]),
                expected_test_hash=c.get("expected_test_hash"),
                exit_code=c["exit_code"],
                res_status=c["res_status"],
            )
            self.assertEqual(got, c["expected"], c["id"])
        for c in vec["canonical_example_extraction_cases"]:
            got_stmts = extract_example_assertions(
                c["prompt"], entry_point=c["entry_point"]
            )
            self.assertEqual(got_stmts, c["expected_statements"], c["id"])

    def test_ed25519_vectors_match_the_code(self):
        vec = load("ed25519_vectors.json")
        self.assertEqual(vec["schema_version"], 1)
        cases = vec["cases"]
        self.assertEqual(vec["total_cases"], len(cases))
        self.assertGreaterEqual(len(cases), 176)
        for c in cases:
            pk = bytes.fromhex(c["public_key_hex"])
            msg = bytes.fromhex(c["message_hex"])
            sig = bytes.fromhex(c["signature_hex"])
            self.assertEqual(ed25519_ref.verify(pk, msg, sig), c["expected"], c["id"])

    def test_checked_in_files_are_in_sync_with_generators(self):
        """If this fails the policy changed: run `python conformance.py` AND review the vector diff."""
        self.assertEqual(
            load("tier_policy_vectors.json"),
            json.loads(json.dumps(conformance.tier_policy_vectors())),
        )
        self.assertEqual(
            load("url_policy_vectors.json"), conformance.url_policy_vectors()
        )
        self.assertEqual(
            load("ingest_vectors.json"),
            json.loads(json.dumps(conformance.ingest_vectors())),
        )
        self.assertEqual(
            load("verify_loop_vectors.json"),
            json.loads(json.dumps(conformance.verify_loop_vectors())),
        )
        self.assertEqual(
            load("ed25519_vectors.json"),
            json.loads(json.dumps(conformance.ed25519_vectors())),
        )

    def test_multicast_and_unspecified_addresses_are_rejected(self):
        for url in (
            "http://224.0.0.1/",
            "http://239.255.255.250/",
            "http://[ff02::1]/",
            "http://0.0.0.0/",
            "http://240.0.0.1/",
        ):
            with self.assertRaises(UrlRejected, msg=url):
                validate_url(url)


if __name__ == "__main__":
    unittest.main()
