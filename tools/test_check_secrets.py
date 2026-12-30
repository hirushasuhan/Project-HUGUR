#!/usr/bin/env python3
"""Unit tests and negative controls for tools/check_secrets.py.

All synthetic secret inputs are constructed dynamically at runtime so
`tools/check_secrets.py` stays clean at rest (AGENTS.md Section 3.5).
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools import check_secrets

REPO_ROOT = Path(__file__).resolve().parent.parent


def _pem_header(kind: str = "") -> str:
    prefix = f"{kind} " if kind else ""
    return "".join(["-----", "BEGIN ", prefix, "PRIVATE ", "KEY-----"])


class TestCheckSecrets(unittest.TestCase):
    """Positive and negative controls for repository secret leak detection."""

    def _audit_synthetic_repo(self, files: dict[str, str]) -> tuple[bool, list[str]]:
        with tempfile.TemporaryDirectory(prefix="hugur-check-secrets-") as tmp:
            root = Path(tmp)
            tracked: list[Path] = []
            for rel, content in files.items():
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
                tracked.append(target)

            with mock.patch.object(
                check_secrets, "get_tracked_files", return_value=tracked
            ):
                return check_secrets.audit_repository_secrets(root)

    def test_every_secret_pattern_has_positive_detection(self) -> None:
        # Dynamically build one sample matching each pattern in SECRET_PATTERNS.
        samples_by_label: dict[str, list[str]] = {
            "Google Cloud / Gemini API Key": [
                "".join(["AI", "za", "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r"])
            ],
            "OpenAI API Key": [
                "".join(["sk-", "aB1cD2eF3gH4iJ5kL6mN7oP8qR9sT0uV1wX2"]),
                "".join(["sk-proj-", "aB1cD2eF3gH4iJ5kL6mN7oP8qR9sT0uV1wX2"]),
            ],
            "Groq API Key": [
                "".join(["gsk_", "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0U1"])
            ],
            "GitHub Personal Access Token": [
                "".join(["ghp_", "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"])
            ],
            "GitHub Fine-Grained Token": [
                "".join(
                    [
                        "github_pat_",
                        "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0U1v2W3x4Y5z6",
                    ]
                )
            ],
            "HuggingFace API Token": [
                "".join(["hf_", "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7"])
            ],
            "xAI API Key": [
                "".join(["xai-", "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0"])
            ],
            "Cryptographic Private Key": [
                _pem_header(""),
                _pem_header("RSA"),
                _pem_header("EC"),
                _pem_header("DSA"),
                _pem_header("OPENSSH"),
                _pem_header("ENCRYPTED"),
                _pem_header("ED25519"),
            ],
        }

        declared_labels = {label for _, label in check_secrets.SECRET_PATTERNS}
        self.assertEqual(
            set(samples_by_label.keys()),
            declared_labels,
            "Every SECRET_PATTERNS entry must be covered by TestCheckSecrets",
        )

        for label, samples in samples_by_label.items():
            for idx, secret_val in enumerate(samples):
                with self.subTest(label=label, sample_index=idx):
                    passed, violations = self._audit_synthetic_repo(
                        {"src/config.py": f'TOKEN = "{secret_val}"\n'}
                    )
                    self.assertFalse(
                        passed,
                        f"Expected detection for {label} (sample #{idx})",
                    )
                    self.assertTrue(
                        any("[LEAK DETECTED]" in v and label in v for v in violations),
                        f"Expected violation mentioning {label!r}, got {violations}",
                    )

    def test_mock_fake_and_placeholder_strings_are_exempt(self) -> None:
        exempt_samples = [
            "".join(["sk-", "fake", "1234567890abcdef1234567890abcdef"]),
            "".join(["sk-", "mock", "1234567890abcdef1234567890abcdef"]),
            "".join(["xai-", "placeholder", "1234567890abcdef1234567890"]),
            "".join(["hf_", "FAKE", "1234567890abcdef1234567890abcdef"]),
            "".join(["ghp_", "Mock", "1234567890abcdef1234567890abcdef"]),
        ]
        for idx, sample in enumerate(exempt_samples):
            with self.subTest(sample_index=idx):
                passed, violations = self._audit_synthetic_repo(
                    {"src/example.py": f'TEST_KEY = "{sample}"\n'}
                )
                self.assertTrue(
                    passed,
                    f"Expected mock/fake/placeholder token to be exempt; got {violations}",
                )
                self.assertEqual(violations, [])

    def test_forbidden_filenames_fail_closed(self) -> None:
        forbidden_cases = [
            "cloud_ai.json",
            ".env",
            "config/.env",
            "config/prod.credentials.json",
            "deploy/backup.release.key",
            "credentials.json",
            "release.key",
            "tokens.json",
        ]
        for rel_path in forbidden_cases:
            with self.subTest(rel_path=rel_path):
                passed, violations = self._audit_synthetic_repo(
                    {rel_path: "clean content\n"}
                )
                self.assertFalse(
                    passed,
                    f"Forbidden filename {rel_path!r} must fail closed",
                )
                self.assertTrue(
                    any(
                        "[FORBIDDEN FILE]" in v and rel_path in v.replace("\\", "/")
                        for v in violations
                    ),
                    f"Expected [FORBIDDEN FILE] violation for {rel_path!r}, got {violations}",
                )

    def test_exempt_paths_skip_content_scan_only(self) -> None:
        token = "".join(["hf_", "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7"])
        passed, violations = self._audit_synthetic_repo(
            {"docs/evidence/sample.log": f"token={token}\n"}
        )
        self.assertTrue(passed, f"Exempt path should pass; got {violations}")
        self.assertEqual(violations, [])

    def test_live_repository_passes_with_zero_violations(self) -> None:
        passed, violations = check_secrets.audit_repository_secrets(REPO_ROOT)
        self.assertTrue(
            passed,
            f"Live repository must pass check_secrets with zero violations; got {violations}",
        )
        self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
