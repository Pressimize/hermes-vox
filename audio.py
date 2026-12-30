"""Checks for synthesized audio: WAV by structure, compressed formats by a real decode."""

from __future__ import annotations

import io
import wave

from .decode import DEFAULT_TIMEOUT, decode

FORMATS = ("wav", "ogg", "opus", "mp3", "flac")


def is_valid(data: bytes, fmt: str, timeout: float = DEFAULT_TIMEOUT) -> bool:
    if fmt == "wav":
        try:
            with wave.open(io.BytesIO(data)) as wav:
                expected = wav.getnframes() * wav.getsampwidth() * wav.getnchannels()
                return expected > 0 and len(wav.readframes(wav.getnframes())) == expected
        except (EOFError, wave.Error):
            return False
    return decode(data, fmt, timeout) is not None
