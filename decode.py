"""Bounded offline decoding of compressed audio through a local ffmpeg.

Audio goes in on stdin and only the ``pipe`` protocol is allowed, so nothing in a file can make
ffmpeg open a path or URL. Demuxer and decoder are fixed per format. Anything that is not a clean,
complete decode yields None.

``decode.py`` is identical in hermes-verba and hermes-vox.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from typing import Optional

SAMPLE_RATE = 16000  # output: mono signed 16-bit little-endian PCM
MAX_INPUT_BYTES = 32 * 1024 * 1024
MAX_SECONDS = 1800
DEFAULT_TIMEOUT = 20.0

# format -> (demuxer, decoders)
_CODECS = {
    "ogg": ("ogg", "opus,libopus"),
    "opus": ("ogg", "opus,libopus"),
    "mp3": ("mp3", "mp3,mp3float"),
    "flac": ("flac", "flac"),
}


def find_ffmpeg() -> Optional[str]:
    """``FFMPEG_PATH`` if set (no fallback), else Hermes' own lookup, else PATH."""
    explicit = os.environ.get("FFMPEG_PATH", "").strip()
    if explicit:
        return explicit if os.path.isfile(explicit) else None
    try:
        from speech.transcription.audio import _find_ffmpeg_binary
    except ImportError:
        return shutil.which("ffmpeg")
    return _find_ffmpeg_binary() or shutil.which("ffmpeg")


def _complete_ogg(data: bytes) -> bool:
    """Whole pages only, the last one flagged end-of-stream. ffmpeg accepts truncated files."""
    offset, flags = 0, 0
    while offset < len(data):
        header = data[offset:offset + 27]
        if len(header) < 27 or not header.startswith(b"OggS"):
            return False
        table = data[offset + 27:offset + 27 + header[26]]
        if len(table) < header[26]:
            return False
        flags = header[5]
        offset += 27 + len(table) + sum(table)
    return offset == len(data) and bool(flags & 0x04)


def decode(data: bytes, fmt: str, timeout: float = DEFAULT_TIMEOUT) -> Optional[bytes]:
    """PCM of *data*, or None: bad or oversized data, wrong codec, no decoder, timeout."""
    if fmt not in _CODECS or not data or len(data) > MAX_INPUT_BYTES:
        return None
    demuxer, decoders = _CODECS[fmt]
    if demuxer == "ogg" and not _complete_ogg(data):
        return None
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return None
    # One second more than allowed, so that longer audio is rejected instead of cut.
    command = [
        ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-xerror",
        "-err_detect", "+crccheck+explode", "-protocol_whitelist", "pipe",
        "-codec_whitelist", decoders, "-f", demuxer, "-i", "pipe:0",
        "-map", "0:a:0", "-t", str(MAX_SECONDS + 1),
        "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "pipe:1",
    ]
    try:
        done = subprocess.run(
            command, input=data, capture_output=True, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    # ffmpeg can report damage (e.g. an Ogg CRC mismatch) and still exit 0.
    if done.returncode or done.stderr.strip():
        return None
    if not done.stdout or len(done.stdout) > MAX_SECONDS * SAMPLE_RATE * 2:
        return None
    return done.stdout
