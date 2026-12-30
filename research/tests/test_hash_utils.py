import hashlib
import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path

try:
    import _bootstrap  # noqa: E402, F401
except ImportError:
    from research.tests import _bootstrap  # noqa: E402, F401
from research import hash_utils, sidecar_installer, updater


class TestHashUtils(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_sha256_file_str_and_path_inputs(self):
        samples = [
            ("empty.bin", b""),
            ("small.txt", b"hello hugur sha256\n"),
            ("large.bin", b"A" * (2 * 1024 * 1024 + 137)),
        ]
        for name, data in samples:
            p = self.tmp / name
            p.write_bytes(data)
            expected = hashlib.sha256(data).hexdigest()

            digest_path = hash_utils.sha256_file(p)
            digest_str = hash_utils.sha256_file(str(p))

            self.assertEqual(digest_path, expected)
            self.assertEqual(digest_str, expected)
            self.assertEqual(len(digest_path), 64)
            self.assertEqual(digest_path, digest_path.lower())

    def test_sha256_file_missing_raises(self):
        missing = self.tmp / "does_not_exist.bin"
        with self.assertRaises(FileNotFoundError):
            hash_utils.sha256_file(missing)

    def test_research_modules_reexport_and_match(self):
        sample = self.tmp / "payload.bin"
        data = b"release-integrity-check-bytes" * 4096
        sample.write_bytes(data)
        expected = hashlib.sha256(data).hexdigest()

        self.assertIs(updater.sha256_file, hash_utils.sha256_file)
        self.assertIs(sidecar_installer.sha256_file, hash_utils.sha256_file)
        self.assertFalse(hasattr(sidecar_installer, "_sha256_file"))
        self.assertEqual(updater.sha256_file(str(sample)), expected)
        self.assertEqual(sidecar_installer.sha256_file(sample), expected)

    def test_cross_module_sha256_parity(self):
        repo_root = Path(__file__).resolve().parent.parent.parent
        sample = self.tmp / "parity.bin"
        data = b"cross-module-digest-parity-check" * 2048
        sample.write_bytes(data)
        expected = hashlib.sha256(data).hexdigest()

        module_targets = [
            (
                "packaging_build_payload",
                repo_root / "packaging" / "build_payload.py",
                "sha256_file",
            ),
            ("tools_check_pins", repo_root / "tools" / "check_pins.py", "sha256_file"),
            (
                "tools_check_n_plus_1",
                repo_root / "tools" / "check_n_plus_1.py",
                "sha256_file",
            ),
            (
                "tools_package_release",
                repo_root / "tools" / "package_release.py",
                "sha256_file",
            ),
            (
                "desktop_apply_pending_update",
                repo_root / "desktop" / "apply_pending_update.py",
                "_sha256_file",
            ),
        ]
        for mod_name, mod_path, fn_name in module_targets:
            spec = importlib.util.spec_from_file_location(mod_name, mod_path)
            self.assertIsNotNone(spec)
            mod = importlib.util.module_from_spec(spec)
            assert spec.loader is not None
            spec.loader.exec_module(mod)
            fn = getattr(mod, fn_name)
            actual = fn(sample)
            self.assertEqual(actual, expected, f"Mismatch in {mod_path.name}:{fn_name}")
            self.assertEqual(len(actual), 64)
            self.assertEqual(actual, actual.lower())


if __name__ == "__main__":
    unittest.main()
