import asyncio
import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

import support  # noqa: F401
from cloud_support import SECRET, Opener, profile
from vox import audio, cloud, cloud_tts
from vox.decode import find_ffmpeg
from vox.provider import VoxProvider

MP3 = b"ID3 not really audio"
KEYED = ("elevenlabs", "mistral", "openrouter", "fish-audio")
PROXY = f"http://user:{SECRET}@proxy.lan:3128"


class Edge:
    """Stands in for the ``edge_tts`` package."""

    def __init__(self, chunks=(MP3,), error=None, delay=0.0):
        self.chunks, self.error, self.delay, self.calls = chunks, error, delay, []

    def Communicate(self, text, voice, **kwargs):
        self.calls.append((text, voice, kwargs))
        fake = self

        class Communicate:
            async def stream(self):
                await asyncio.sleep(fake.delay)
                if fake.error:
                    raise fake.error
                yield {"type": "SentenceBoundary"}
                for data in fake.chunks:
                    yield {"type": "audio", "data": data}

        return Communicate()


class CloudTtsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.out = str(Path(self.dir.name) / "reply.mp3")
        profile(self, **{name: SECRET for name in
                         ("ELEVENLABS_API_KEY", "MISTRAL_API_KEY", "OPENROUTER_API_KEY", "FISH_API_KEY")})
        # MP3 targets are written as received, so these tests need no real ffmpeg.
        patcher = mock.patch.object(cloud_tts, "find_ffmpeg", lambda: "ffmpeg")
        patcher.start()
        self.addCleanup(patcher.stop)

    def reply(self, name):
        return {"audio_data": base64.b64encode(MP3).decode()} if name == "mistral" else MP3

    def options(self, name, **extra):
        return {"voice": "abc123", **extra} if name in ("elevenlabs", "openrouter") else extra

    def run_stage(self, name, language="de", speed=None, **options):
        opener = Opener(self.reply(name))
        cloud_tts.STAGES[name](opener).synthesize(
            "Zu 64 percent <laugh> fertig.", self.out, language=language, speed=speed,
            options=self.options(name, **options))
        self.assertEqual(Path(self.out).read_bytes(), MP3)
        request = opener.requests[0]
        return request, json.loads(request.data)

    def status(self, name, reply=None, **options):
        opener = Opener(reply if reply is not None else self.reply(name))
        Path(self.out).unlink(missing_ok=True)
        with self.assertRaises(cloud.StageError) as caught:
            cloud_tts.STAGES[name](opener).synthesize(
                "Hallo.", self.out, language="de", options=self.options(name, **options))
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertFalse(Path(self.out).exists())
        return caught.exception.status

    def test_elevenlabs_request(self):
        request, body = self.run_stage("elevenlabs", speed=2.0, stability=0.4, similarity=7)
        self.assertEqual(request.full_url,
                         "https://api.elevenlabs.io/v1/text-to-speech/abc123?output_format=mp3_44100_128")
        self.assertEqual(request.get_header("Xi-api-key"), SECRET)
        self.assertEqual(body, {"text": "Zu 64 Prozent fertig.", "model_id": "eleven_multilingual_v2",
                                "voice_settings": {"stability": 0.4, "similarity_boost": 1.0, "speed": 1.2}})
        _, body = self.run_stage("elevenlabs", model="eleven_flash_v2_5")
        self.assertEqual((body["language_code"], "voice_settings" in body), ("de", False))
        self.assertEqual(self.status("elevenlabs", voice="../voices"), "invalid_config")

    def test_mistral_request(self):
        request, body = self.run_stage("mistral", expressiveness=9)
        self.assertEqual(request.full_url, "https://api.mistral.ai/v1/audio/speech")
        self.assertEqual(body, {"model": "voxtral-mini-tts-3-1", "input": "Zu 64 Prozent fertig.",
                                "voice_id": "voice_481", "response_format": "mp3", "language": "de",
                                "expressiveness": 4.0})
        _, body = self.run_stage("mistral", language="en", voice={"de": "a", "en": "b"})
        self.assertEqual((body["voice_id"], body["input"]), ("b", "Zu 64 percent fertig."))

    def test_openrouter_request_and_voices_per_model(self):
        request, body = self.run_stage("openrouter", speed=1.5, model="microsoft/mai-voice-2.1")
        self.assertEqual(request.full_url, "https://openrouter.ai/api/v1/audio/speech")
        self.assertEqual((body["voice"], body["speed"], body["response_format"]), ("abc123", 1.5, "mp3"))
        _, body = self.run_stage("openrouter", speed=1.5)
        self.assertNotIn("speed", body)
        self.assertEqual(self.status("openrouter", voice="", model="fish-audio/s2.1-pro"), "no_voice")

    def test_fish_request(self):
        request, body = self.run_stage("fish-audio", speed=1.2)
        self.assertEqual((request.full_url, request.get_header("Model")), ("https://api.fish.audio/v1/tts", "s3-pro"))
        self.assertEqual(body, {"text": "Zu 64 Prozent fertig.", "format": "mp3", "language": "de",
                                "prosody": {"speed": 1.2}})
        _, body = self.run_stage("fish-audio", speed=1.2, model="s3-pro-free", voice="ref")
        self.assertEqual((body["reference_id"], "prosody" in body), ("ref", False))

    def test_failures_are_one_fixed_word(self):
        for name in KEYED:
            with self.subTest(name):
                for reply, expected in ((401, "auth"), (429, "rate_limited"), (500, "server_error"),
                                        (b"", "bad_response"), (OSError(SECRET), "network")):
                    self.assertEqual(self.status(name, reply), expected)
        for reply in ({"audio_data": "%%%"}, {"error": SECRET}, b"<html>"):
            self.assertEqual(self.status("mistral", reply), "bad_response")

    def test_retired_or_foreign_models_are_refused_before_sending(self):
        for name, model in (("fish-audio", "s1"), ("elevenlabs", "eleven_flash_v2"),
                            ("mistral", "mistralai/voxtral-mini-tts-3-1"), ("openrouter", "s3-pro")):
            self.assertEqual(self.status(name, model=model), "unsupported_model")

    def test_nothing_is_sent_without_ffmpeg(self):
        opener = Opener(MP3)
        with mock.patch.object(cloud_tts, "find_ffmpeg", lambda: None):
            for name, stage in cloud_tts.STAGES.items():
                self.assertFalse(stage().is_available(), name)
            with self.assertRaisesRegex(cloud.StageError, "no_ffmpeg"):
                cloud_tts.ElevenLabs(opener).synthesize("Hallo.", self.out, options={"voice": "a"})
        self.assertEqual(opener.requests, [])

    def edge(self, fake, **kwargs):
        with mock.patch.dict(sys.modules, {"edge_tts": fake}):
            kwargs.setdefault("options", {"proxy": "http://proxy.lan:3128"})
            cloud_tts.Edge().synthesize("Hallo.", self.out, language="de", **kwargs)

    def edge_status(self, fake, **kwargs):
        with self.assertRaises(cloud.StageError) as caught:
            self.edge(fake, **kwargs)
        self.assertNotIn(SECRET, str(caught.exception))
        return caught.exception.status

    def test_edge_uses_the_explicit_proxy(self):
        fake = Edge(chunks=(MP3[:4], MP3[4:]))
        self.edge(fake, speed=1.25)
        self.assertEqual(Path(self.out).read_bytes(), MP3)
        _, voice, kwargs = fake.calls[0]
        self.assertEqual((voice, kwargs["proxy"], kwargs["rate"]),
                         ("de-DE-KatjaNeural", "http://proxy.lan:3128", "+25%"))

    def test_edge_never_connects_without_a_proxy(self):
        fake = Edge()
        with mock.patch.dict(os.environ, {"HTTPS_PROXY": "http://environment.lan:1"}):
            for options in ({}, {"proxy": ""}, {"proxy": "proxy.lan:3128"}, {"proxy": "socks5://proxy.lan:1"}):
                self.assertEqual(self.edge_status(fake, options=options), "no_proxy")
        self.assertEqual(fake.calls, [])

    def test_edge_proxy_secret_wins_and_failures_do_not_quote_it(self):
        profile(self, EDGE_TTS_PROXY=PROXY)
        fake = Edge(error=RuntimeError(f"cannot connect to {PROXY}"))
        self.assertEqual(self.edge_status(fake, options={}), "network")
        self.assertEqual(fake.calls[0][2]["proxy"], PROXY)
        self.assertEqual(self.edge_status(Edge(delay=5), options={}, timeout=0.05), "timeout")
        cancel = threading.Event()
        cancel.set()
        self.assertEqual(self.edge_status(Edge(), options={}, cancel=cancel), "timeout")

    def provider(self, opener, names=KEYED, **settings):
        stages = {name: cloud_tts.STAGES[name](opener) for name in names}
        settings.setdefault("chain", [{"stage": n, "enabled": True, "cloud_opt_in": True, "voice": "v1"}
                                      for n in names])
        return VoxProvider(lambda: settings, stages, cancelled=lambda: False)

    def test_local_only_and_missing_opt_in_never_read_keys_probe_or_send(self):
        opener = Opener(MP3)
        names = tuple(cloud_tts.STAGES)
        chain = [{"stage": n, "enabled": True, "voice": "v1"} for n in names]
        with mock.patch.object(cloud, "secret", side_effect=AssertionError("key read")), \
                mock.patch.object(cloud_tts, "find_ffmpeg", side_effect=AssertionError("probed")):
            for settings, status in (({}, "blocked_local_only"), ({"local_only": False}, "needs_opt_in")):
                provider = self.provider(opener, names, chain=chain, **settings)
                self.assertFalse(provider.is_available())
                self.assertEqual(provider.list_voices(), [])
                with self.assertRaisesRegex(RuntimeError, status):
                    provider.synthesize("Hallo.", self.out)
        self.assertEqual(opener.requests, [])

    def test_voices_are_the_configured_ones_without_discovery(self):
        opener = Opener(MP3)
        provider = self.provider(opener, ("mistral", "elevenlabs"), local_only=False)
        self.assertEqual([(v["id"], v["language"]) for v in provider.list_voices("de")], [("v1", "de")] * 2)
        self.assertEqual(opener.requests, [])
        profile(self)
        self.assertEqual(provider.list_voices(), [])

    def test_chain_falls_back_and_reports_without_secrets(self):
        with mock.patch.object(audio, "decode", lambda data, fmt, timeout: b"pcm"):
            opener = Opener(429, {"audio_data": base64.b64encode(MP3).decode()})
            with self.assertLogs("vox", "INFO") as logs:
                self.provider(opener, ("elevenlabs", "mistral"), local_only=False).synthesize("Hallo.", self.out)
            self.assertEqual(Path(self.out).read_bytes(), MP3)
        with self.assertRaises(RuntimeError) as caught:
            self.provider(Opener(401), ("elevenlabs", "mistral"), local_only=False).synthesize("Hallo.", self.out)
        self.assertEqual(str(caught.exception), "Vox failed: elevenlabs=auth, mistral=auth")
        self.assertNotIn(SECRET, str(logs.output))


class ConversionTest(unittest.TestCase):
    @unittest.skipUnless(find_ffmpeg(), "needs ffmpeg")
    def test_vendor_mp3_becomes_every_target_format(self):
        mp3 = subprocess.run(
            [find_ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "sine=duration=0.5", "-f", "mp3", "pipe:1"],
            capture_output=True, check=True).stdout
        with tempfile.TemporaryDirectory() as work:
            for fmt in audio.FORMATS:
                path = os.path.join(work, f"a.{fmt}")
                cloud_tts.deliver(mp3, path, 20)
                self.assertTrue(audio.is_valid(Path(path).read_bytes(), fmt), fmt)
            with self.assertRaisesRegex(cloud.StageError, "bad_response"):
                cloud_tts.deliver(b"<html>error</html>", os.path.join(work, "b.ogg"), 20)


if __name__ == "__main__":
    unittest.main()
