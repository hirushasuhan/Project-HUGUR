"""Isolated faster-whisper subprocess; arguments are validated by the bridge."""

# ruff: noqa: E402

from __future__ import annotations

import json
import sys

sys.dont_write_bytecode = True

import av
from faster_whisper import WhisperModel


def _compat_av_open(orig_open):
    def _wrapped(*args, **kwargs):
        try:
            return orig_open(*args, **kwargs)
        except TypeError as exc:
            if "metadata_errors" in str(exc) and "metadata_errors" in kwargs:
                patched = dict(kwargs)
                patched.pop("metadata_errors", None)
                return orig_open(*args, **patched)
            raise

    return _wrapped


def main() -> int:
    audio_path, model_name, language = sys.argv[1:4]
    av.open = _compat_av_open(av.open)
    model = WhisperModel(
        model_name, device="cpu", compute_type="int8", local_files_only=True
    )
    segments, info = model.transcribe(
        audio_path, language=language or None, vad_filter=True
    )
    print(
        json.dumps(
            {
                "text": " ".join(
                    str(segment.text or "").strip() for segment in segments
                ).strip(),
                "language": getattr(info, "language", language),
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
