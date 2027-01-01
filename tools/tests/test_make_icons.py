#!/usr/bin/env python3
"""Unit tests for tools/make_icons.py."""

from __future__ import annotations

import importlib
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from tools.tests import _bootstrap  # noqa: F401
except ModuleNotFoundError:
    import _bootstrap  # type: ignore[no-redef]  # noqa: F401


def _build_stub_pil_modules() -> dict[str, types.ModuleType]:
    """Build a minimal stdlib-only PIL stub so tests run with zero skips when Pillow is absent."""

    class _FakeResampling:
        LANCZOS = 1

    class _FakeImage:
        def __init__(self, mode: str, size: tuple[int, int], color: object = (0, 0, 0)):
            self.mode = mode
            self.size = size
            self.width, self.height = size
            self._color = color

        def convert(self, mode: str) -> _FakeImage:
            return _FakeImage(mode, self.size, self._color)

        def getpixel(self, _xy: tuple[int, int]) -> tuple[int, int, int]:
            return (0, 0, 0)

        def getbbox(self) -> tuple[int, int, int, int]:
            return (8, 8, max(16, self.width - 8), max(16, self.height - 8))

        def crop(self, box: tuple[int, int, int, int]) -> _FakeImage:
            return _FakeImage(self.mode, (box[2] - box[0], box[3] - box[1]))

        def paste(self, _im: _FakeImage, _pos: tuple[int, int]) -> None:
            return None

        def resize(self, size: tuple[int, int], _resample: object = None) -> _FakeImage:
            return _FakeImage(self.mode, size, self._color)

        def quantize(self, colors: int = 256, method: object = None) -> _FakeImage:
            return _FakeImage("P", self.size, self._color)

        def save(self, fp: Path | str, format: str = "PNG", **_kwargs: object) -> None:
            Path(fp).write_bytes(
                f"FAKE-{format}-{self.width}x{self.height}".encode("ascii")
            )

    pil_pkg = types.ModuleType("PIL")
    image_mod = types.ModuleType("PIL.Image")
    image_mod.Resampling = _FakeResampling  # type: ignore[attr-defined]
    image_mod.MEDIANCUT = 0  # type: ignore[attr-defined]
    image_mod.open = lambda _path: _FakeImage("RGB", (64, 64))  # type: ignore[attr-defined]
    image_mod.new = lambda mode, size, color=(0, 0, 0): _FakeImage(mode, size, color)  # type: ignore[attr-defined]

    chops_mod = types.ModuleType("PIL.ImageChops")
    chops_mod.difference = lambda im1, _im2: im1  # type: ignore[attr-defined]

    pil_pkg.Image = image_mod  # type: ignore[attr-defined]
    pil_pkg.ImageChops = chops_mod  # type: ignore[attr-defined]
    return {
        "PIL": pil_pkg,
        "PIL.Image": image_mod,
        "PIL.ImageChops": chops_mod,
    }


def _import_make_icons():
    """Import tools.make_icons using real Pillow if installed, else deterministic stub."""
    try:
        import PIL  # noqa: F401

        return importlib.import_module("tools.make_icons"), None
    except ModuleNotFoundError:
        stubs = _build_stub_pil_modules()
        patcher = patch.dict(sys.modules, stubs)
        patcher.start()
        sys.modules.pop("tools.make_icons", None)
        mod = importlib.import_module("tools.make_icons")
        return mod, patcher


class TestMakeIcons(unittest.TestCase):
    """Baseline unit tests for branding and icon asset generation."""

    def test_generate_assets_fails_closed_when_source_missing(self) -> None:
        make_icons, patcher = _import_make_icons()
        try:
            with tempfile.TemporaryDirectory(prefix="hugur-icons-missing-") as td:
                root = Path(td)
                with self.assertRaises(FileNotFoundError):
                    make_icons.generate_assets(
                        source_logo=root / "nonexistent.png",
                        assets_dir=root / "assets",
                        public_dir=root / "public",
                    )
        finally:
            if patcher is not None:
                patcher.stop()
                sys.modules.pop("tools.make_icons", None)

    def test_generate_assets_creates_packaging_ui_and_tauri_outputs(self) -> None:
        make_icons, patcher = _import_make_icons()
        try:
            with tempfile.TemporaryDirectory(prefix="hugur-icons-test-") as td:
                root = Path(td)
                source_logo = root / "logo.png"
                if patcher is None:
                    from PIL import Image

                    img = Image.new("RGB", (128, 128), (0, 0, 0))
                    for x in range(32, 96):
                        for y in range(32, 96):
                            img.putpixel((x, y), (255, 255, 255))
                    img.save(source_logo, format="PNG")
                else:
                    source_logo.write_bytes(b"FAKE-PNG-INPUT")

                assets_dir = root / "packaging_assets"
                public_dir = root / "public"
                ui_assets_dir = root / "ui_assets"
                tauri_icons_dir = root / "tauri_icons"

                results = make_icons.generate_assets(
                    source_logo=source_logo,
                    assets_dir=assets_dir,
                    public_dir=public_dir,
                    ui_assets_dir=ui_assets_dir,
                    tauri_icons_dir=tauri_icons_dir,
                )

                expected_keys = {
                    "ico",
                    "legacy_ico",
                    "wizard_large",
                    "wizard_small",
                    "public_logo",
                    "ui_logo",
                    "ui_ico",
                    "ui_legacy_ico",
                    "tauri_32x32.png",
                    "tauri_128x128.png",
                    "tauri_128x128@2x.png",
                    "tauri_icon.png",
                    "tauri_icon.ico",
                }
                self.assertEqual(set(results.keys()), expected_keys)
                for key, path in results.items():
                    self.assertTrue(
                        path.is_file(), f"Missing generated asset {key}: {path}"
                    )
                    self.assertGreater(path.stat().st_size, 0)
        finally:
            if patcher is not None:
                patcher.stop()
                sys.modules.pop("tools.make_icons", None)


if __name__ == "__main__":
    unittest.main()
