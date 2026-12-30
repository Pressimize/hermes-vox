"""Local speech synthesis: Supertonic 3 (``supertonic`` package) and Piper voices (sherpa-onnx), CPU only.

Both load from an installed model folder and never reach the network. Vendor packages are
imported on first use.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import os
import random
import re
import subprocess
import threading
import time
import wave
from pathlib import Path
from typing import Any, Mapping, Optional

from .decode import find_ffmpeg
from .german import TAGS, filter_tags, spell_numbers, units_to_german

REQUIRES = {"supertonic": ("supertonic", "onnxruntime", "numpy", "num2words"),
            "piper": ("sherpa_onnx", "numpy")}
CHUNK_CHARS = 300  # synthesized at once; cancellation is checked in between
PAUSE = 0.3
SPEED_RANGE = (0.7, 2.0)
SENTENCES = {"de": "Bitte starte den Server neu. Es ist vierzehn Uhr.",
             "en": "Please restart the server. It is two o'clock."}


def _espeak_removed() -> bool:
    """sherpa-onnx 2.0 dropped espeak-ng: it loads a Piper voice but returns no audio."""
    try:
        return int(importlib.metadata.version("sherpa-onnx").split(".")[0]) >= 2
    except (importlib.metadata.PackageNotFoundError, ValueError):
        return False


def missing(family: str) -> list[str]:
    absent = [name for name in REQUIRES[family] if importlib.util.find_spec(name) is None]
    if family == "piper" and "sherpa_onnx" not in absent and _espeak_removed():
        absent.append("sherpa-onnx<2")
    return absent


def _int(value: Any, default: int, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(low, min(value, high))


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def load_options(family: str, options: Mapping[str, Any]) -> tuple:
    """Settings that need a new model instance when they change."""
    return (_int(options.get("cpu_threads"), min(4, os.cpu_count() or 1), 1, 64),)


def pick_speed(requested: Optional[float], options: Mapping[str, Any], default: float) -> float:
    """The request wins, then the stage's ``speed``: a number or a [min, max] range."""
    value = requested if _number(requested) else options.get("speed")
    if isinstance(value, (list, tuple)) and len(value) == 2 and all(map(_number, value)):
        value = random.uniform(*sorted(value))
    if not _number(value):
        value = default
    return max(SPEED_RANGE[0], min(float(value), SPEED_RANGE[1]))


def chunks(text: str, limit: int = CHUNK_CHARS) -> list[str]:
    """Whole sentences up to *limit* characters. A sentence opening with an expression tag stays with
    the one before it, so that no chunk starts with a tag."""
    out: list[str] = []
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        while len(sentence) > 2 * limit:
            cut = sentence.rfind(" ", 0, limit)
            cut = cut if cut > 0 else limit
            out.append(sentence[:cut])
            sentence = sentence[cut:].strip()
        if out and (sentence.startswith("<") or len(out[-1]) + len(sentence) < limit):
            out[-1] += " " + sentence
        elif sentence:
            out.append(sentence)
    return out


def _join(parts: list, rate: int):
    import numpy

    silence = numpy.zeros(int(PAUSE * rate), dtype="float32")
    joined: list = []
    for part in parts:
        joined += [silence, part] if joined else [part]
    return numpy.concatenate(joined)


def _stop(cancel: Optional[threading.Event], deadline: float) -> None:
    if (cancel is not None and cancel.is_set()) or time.monotonic() >= deadline:
        raise TimeoutError("cancelled or out of time")


class Supertonic:
    def __init__(self, folder: Path, threads: int):
        from supertonic import TTS

        self.model = TTS(model="supertonic-3", model_dir=folder, auto_download=False,
                         intra_op_num_threads=threads, inter_op_num_threads=1)

    def voices(self) -> list[str]:
        return list(self.model.voice_style_names)

    def style(self, options: Mapping[str, Any]):
        """``voice``, or ``blend: {F2: 0.7, F4: 0.3}`` (weights are normalized)."""
        blend = options.get("blend")
        if not blend:
            blend = {options.get("voice") or "F1": 1}
        if not isinstance(blend, Mapping) or not all(
                name in self.voices() and _number(weight) and weight >= 0 for name, weight in blend.items()):
            raise ValueError("unknown voice or invalid blend")
        total = sum(blend.values())
        if total <= 0:
            raise ValueError("invalid blend")
        styles = [(self.model.get_voice_style(name), weight / total) for name, weight in blend.items()]
        mixed = styles[0][0]
        if len(styles) > 1:
            mixed = type(mixed)(sum(w * s.ttl for s, w in styles).astype(mixed.ttl.dtype),
                                sum(w * s.dp for s, w in styles).astype(mixed.dp.dtype))
        return mixed

    def synthesize(self, text: str, *, language, speed, options, timeout, cancel):
        deadline = time.monotonic() + timeout
        if language == "de":
            text = units_to_german(text)
            if options.get("numbers") is not False:
                text = spell_numbers(text)
        allowed = options.get("tags", TAGS)
        text = filter_tags(text, allowed if isinstance(allowed, (list, tuple)) else (),
                           _int(options.get("sentences_per_tag"), 2, 1, 100))
        style, rate = self.style(options), self.model.sample_rate
        speed = pick_speed(speed, options, 1.05)
        parts = []
        for chunk in chunks(text):
            _stop(cancel, deadline)
            audio, _ = self.model.synthesize(
                chunk, voice_style=style, total_steps=_int(options.get("steps"), 8, 1, 100),
                speed=speed, lang=language or "na")
            parts.append(audio.reshape(-1))
        if not parts:
            raise ValueError("no text left to speak")
        return _join(parts, rate), rate


class Piper:
    def __init__(self, folder: Path, threads: int):
        import sherpa_onnx

        if _espeak_removed():
            raise RuntimeError("Piper voices need sherpa-onnx<2: pip install sherpa-onnx==1.13.8 sherpa-onnx-core==1.13.8")
        voices = list(folder.glob("*.onnx"))
        if len(voices) != 1:
            raise FileNotFoundError("expected exactly one voice model")
        config = sherpa_onnx.OfflineTtsConfig(model=sherpa_onnx.OfflineTtsModelConfig(
            vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                model=str(voices[0]), tokens=str(folder / "tokens.txt"), data_dir=str(folder / "espeak-ng-data")),
            num_threads=threads, provider="cpu"))
        if not config.validate():
            raise ValueError("invalid voice model")
        self.model = sherpa_onnx.OfflineTts(config)

    def synthesize(self, text: str, *, language, speed, options, timeout, cancel):
        import numpy

        deadline = time.monotonic() + timeout
        if language == "de":
            text = units_to_german(text)  # espeak reads the numbers itself
        text = filter_tags(text, ())  # Piper voices have no expression tags
        speed = pick_speed(speed, options, 1.0)
        parts, rate = [], 0
        for chunk in chunks(text):
            _stop(cancel, deadline)
            audio = self.model.generate(chunk, sid=0, speed=speed)
            rate = audio.sample_rate
            parts.append(numpy.asarray(audio.samples, dtype="float32"))
        if not parts or not rate:
            raise ValueError("no audio generated")
        return _join(parts, rate), rate


ENGINES = {"supertonic": Supertonic, "piper": Piper}

_ENCODERS = {"ogg": ("libopus", "ogg"), "opus": ("libopus", "ogg"), "mp3": ("libmp3lame", "mp3"),
             "flac": ("flac", "flac")}


def write_audio(path: str, samples, rate: int, timeout: float) -> None:
    """16-bit mono WAV directly; Ogg/Opus, MP3 and FLAC through a local ffmpeg."""
    import numpy

    pcm = (numpy.clip(numpy.asarray(samples, dtype="float32"), -1, 1) * 32767).astype("<i2").tobytes()
    fmt = Path(path).suffix.lstrip(".").lower()
    if fmt == "wav":
        with wave.open(path, "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(rate)
            out.writeframes(pcm)
        return
    ffmpeg = find_ffmpeg()
    if not ffmpeg or fmt not in _ENCODERS:
        raise RuntimeError("no encoder for this format")
    codec, muxer = _ENCODERS[fmt]
    subprocess.run(
        [ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-y", "-protocol_whitelist", "pipe,file",
         "-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", "pipe:0", "-c:a", codec, "-f", muxer, path],
        input=pcm, capture_output=True, check=True, timeout=max(1.0, timeout),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def check(meta: Mapping[str, Any], folder: str, args: Mapping[str, Any]) -> dict:
    """Smoke test (every language must yield audible audio) or benchmark."""
    import numpy

    started = time.monotonic()
    model = ENGINES[meta["family"]](Path(folder), *load_options(meta["family"], {}))
    report: dict[str, Any] = {"seconds_load": round(time.monotonic() - started, 3)}

    def speak(text, language):
        begun = time.monotonic()
        samples, rate = model.synthesize(
            text, language=language, speed=None, options={}, timeout=600, cancel=None)
        seconds = len(samples) / rate
        if seconds < 0.3 or float(numpy.sqrt(numpy.mean(numpy.square(samples)))) < 0.005:
            raise ValueError("the model produced no audible speech")
        return round(time.monotonic() - begun, 3), round(seconds, 3)

    if args.get("bench"):
        language = args["language"]
        if language not in meta["languages"]:
            raise ValueError("this model does not speak that language")
        took, seconds = speak(args.get("input") or SENTENCES[language], language)
        report.update(seconds_inference=took, seconds_audio=seconds,
                      real_time_factor=round(took / seconds, 3))
        return report
    for language in meta["languages"]:
        speak(SENTENCES[language], language)
    return report
