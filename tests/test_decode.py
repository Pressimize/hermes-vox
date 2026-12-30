import io
import math
import random
import struct
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import support  # noqa: F401
from vox import audio, decode
from vox.provider import VoxProvider

FFMPEG = decode.find_ffmpeg()


def speech_like(seconds=1.5, rate=16000):
    """Voiced harmonics with a gliding pitch, a syllable envelope and pauses. Generated, not recorded."""
    noise, phase, samples = random.Random(1), 0.0, []
    for i in range(int(rate * seconds)):
        t = i / rate
        phase += 2 * math.pi * (120 + 30 * math.sin(2 * math.pi * 1.3 * t)) / rate
        envelope = max(0.0, math.sin(2 * math.pi * 3 * t)) ** 0.5
        voice = sum(math.sin(k * phase) / k for k in range(1, 12))
        samples.append(int(6000 * envelope * (voice + noise.uniform(-0.1, 0.1))))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buffer.getvalue()


def encode(source, codec, container):
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder) / f"out.{container}"
        subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-f", "wav", "-i", "pipe:0",
                        "-c:a", codec, str(target)], input=source, check=True, timeout=30)
        return target.read_bytes()


class Stage:
    remote = False

    def __init__(self, data):
        self.data = data

    def is_available(self):
        return True

    def synthesize(self, text, output_path, **kwargs):
        Path(output_path).write_bytes(self.data)


def synthesize(folder, name, *payloads):
    stages = {f"s{i}": Stage(data) for i, data in enumerate(payloads)}
    chain = [{"stage": n, "enabled": True} for n in stages]
    provider = VoxProvider(lambda: {"chain": chain}, stages, cancelled=lambda: False)
    return Path(provider.synthesize("hi", str(Path(folder) / name))).read_bytes()


FABRICATED = {
    "ogg": [b"OggSOpusHeadOggSOggS",
            b"OggS" + bytes(24) + b"OpusHead" + bytes(20) + b"OggSOpusTagsOggS" + bytes(40)],
    "flac": [b"fLaC" + bytes(100)],
    "mp3": [b"\xff\xfb\x90\x00" + bytes(400), b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\xff\xe0" + bytes(300)],
}


class FabricatedTest(unittest.TestCase):
    def test_header_only_fakes_are_refused(self):
        for fmt, payloads in FABRICATED.items():
            for data in payloads:
                with self.subTest(fmt=fmt, data=data[:12]):
                    self.assertFalse(audio.is_valid(data, fmt))


@unittest.skipUnless(FFMPEG, "ffmpeg not found")
class DecodeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = speech_like()
        cls.good = {"ogg": encode(source, "libopus", "ogg"), "mp3": encode(source, "libmp3lame", "mp3"),
                    "flac": encode(source, "flac", "flac")}
        cls.vorbis = encode(source, "libvorbis", "ogg")
        cls.mp2 = encode(source, "mp2", "mp2")

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def test_real_audio_is_accepted(self):
        for fmt, data in self.good.items():
            with self.subTest(fmt=fmt):
                pcm = decode.decode(data, fmt)
                self.assertAlmostEqual(len(pcm) / 2 / decode.SAMPLE_RATE, 1.5, delta=0.1)
                self.assertEqual(synthesize(self.dir.name, f"r.{fmt}", data), data)

    def test_wrong_codec_is_refused(self):
        for data, fmt in ((self.vorbis, "ogg"), (self.mp2, "mp3"), (self.good["mp3"], "ogg"),
                          (self.good["ogg"], "mp3"), (self.good["ogg"], "flac")):
            with self.subTest(fmt=fmt):
                self.assertIsNone(decode.decode(data, fmt))

    def test_damaged_audio_is_refused(self):
        ogg, flac = self.good["ogg"], self.good["flac"]
        flipped = bytearray(ogg)
        flipped[len(ogg) // 2] ^= 0xFF
        for data, fmt in ((ogg[:len(ogg) * 2 // 3], "ogg"), (ogg[:-1], "ogg"), (bytes(flipped), "ogg"),
                          (flac[:len(flac) * 2 // 3], "flac")):
            with self.subTest(fmt=fmt, size=len(data)):
                self.assertIsNone(decode.decode(data, fmt))

    def test_bad_audio_falls_through_to_the_next_stage(self):
        for fmt, data in self.good.items():
            with self.subTest(fmt=fmt):
                self.assertEqual(synthesize(self.dir.name, f"r.{fmt}", FABRICATED[fmt][0], data), data)

    def test_limits_and_timeout_fail_closed(self):
        ogg = self.good["ogg"]
        with mock.patch.object(decode, "MAX_SECONDS", 1):
            self.assertIsNone(decode.decode(ogg, "ogg"))
        with mock.patch.object(decode, "MAX_INPUT_BYTES", len(ogg) - 1):
            self.assertIsNone(decode.decode(ogg, "ogg"))
        with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("ffmpeg", 1)):
            self.assertIsNone(decode.decode(ogg, "ogg"))


class NoDecoderTest(unittest.TestCase):
    def test_compressed_output_fails_closed_and_wav_still_works(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.dict("os.environ", {"FFMPEG_PATH": str(Path(folder) / "missing")}):
            self.assertIsNone(decode.find_ffmpeg())
            with self.assertRaisesRegex(RuntimeError, "s0=error"):
                synthesize(folder, "r.ogg", b"OggSOpusHeadOggSOggS")
            wav = speech_like(0.1)
            self.assertEqual(synthesize(folder, "r.wav", wav), wav)


if __name__ == "__main__":
    unittest.main()
