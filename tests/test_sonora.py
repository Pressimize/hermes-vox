"""Sonora stage against a fixture server following Sonora's SPEC.md. No real server, no model."""

import io
import json
import logging
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import support  # noqa: F401
from cloud_support import SECRET, profile
from server_support import FakeServer
from vox import audio, catalogs, sonora
from vox.decode import find_ffmpeg
from vox.provider import VoxProvider
from vox.routing import StageError


def wav():
    out = io.BytesIO()
    with wave.open(out, "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(24000)
        target.writeframes(b"\x00\x10\x00\xf0" * 6000)
    return out.getvalue()


VOICES = {"neutts-mini-1": [{"id": "lena", "name": "Lena", "languages": ["de"]},
                            {"id": "shared", "name": "Shared", "languages": ["en"]}],
          "pokka-mini": [{"id": "shared", "name": "Shared", "languages": ["en"]},
                         {"id": "../bad", "name": "bad"}]}


class SonoraTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.dir = Path(work.name)
        self.out = str(self.dir / "reply.wav")
        profile(self, SONORA_API_KEY=SECRET)
        self.server = FakeServer(self)
        self.server.route("/v1/audio/speech", wav(), headers={"Content-Type": "audio/wav"})
        self.server.route("/v1/models", {"object": "list", "data": [
            {"id": "neutts-mini-1", "languages": ["de", "en"]}, {"id": "pokka-mini", "languages": ["en"]}]})
        self.server.route("/v1/voices", lambda path: {"data": VOICES[path.split("model=")[1]]})
        self.stage = sonora.Sonora(cache=catalogs.Cache(lambda: self.dir / "catalog"))
        patcher = mock.patch.object(sonora, "find_ffmpeg", lambda: find_ffmpeg() or "ffmpeg")
        patcher.start()
        self.addCleanup(patcher.stop)

    def options(self, **extra):
        return dict({"base_url": self.server.url, "voice": "lena"}, **extra)

    def speak(self, text="Guten Tag.", out=None, language="de", speed=None, **options):
        self.stage.synthesize(text, out or self.out, language=language, speed=speed,
                              options=self.options(**options), timeout=10)

    def status(self, *args, **kwargs):
        try:
            self.speak(*args, **kwargs)
        except StageError as error:
            return error.status
        return "ok"

    def body(self):
        return json.loads(self.server.requests[-1][3])

    def test_request_and_wav_answer(self):
        self.speak(speed=1.5)
        method, path, headers, _ = self.server.requests[0]
        self.assertEqual((method, path, headers["Authorization"]), ("POST", "/v1/audio/speech", f"Bearer {SECRET}"))
        self.assertEqual(self.body(), {"model": "neutts-mini-1", "input": "Guten Tag.", "voice": "lena",
                                       "language": "de", "response_format": "wav"})  # no speed
        self.assertEqual(Path(self.out).read_bytes(), wav())

    @unittest.skipUnless(find_ffmpeg(), "needs ffmpeg")
    def test_other_formats_are_converted_locally(self):
        for fmt in ("ogg", "mp3", "flac"):
            out = self.dir / f"reply.{fmt}"
            self.speak(out=str(out))
            self.assertTrue(audio.is_valid(out.read_bytes(), fmt), fmt)

    def test_language_without_a_hint(self):
        for voice, expected in (({"en": "shared"}, "en"), ({"de": "lena", "en": "shared"}, "de"), ("lena", "de")):
            self.speak(language=None, voice=voice)
            self.assertEqual(self.body()["language"], expected, voice)
        self.stage.refresh_catalog(self.options())
        self.speak(language=None, voice="shared")  # the catalog knows it speaks English
        self.assertEqual(self.body()["language"], "en")

    def test_nothing_is_sent_without_voice_or_above_the_limit(self):
        self.assertEqual(self.status(voice=""), "no_voice")
        self.assertEqual(self.status(voice={"en": "shared"}, language="de"), "no_voice")
        self.assertEqual(self.status("a. " * 2000), "text_too_long")
        self.assertEqual(self.server.requests, [])

    def test_unusable_answers(self):
        for reply in (b"", b"<html>", wav()[:100]):
            self.server.route("/v1/audio/speech", reply)
            self.assertEqual(self.status(), "bad_response", reply[:10])
            self.assertFalse(Path(self.out).exists())

    def test_discovery_and_voices_by_model_and_language(self):
        self.stage.refresh_catalog(self.options())
        self.assertEqual(self.server.paths,
                         ["/v1/models", "/v1/voices?model=neutts-mini-1", "/v1/voices?model=pokka-mini"])
        found = self.stage.catalog(self.options())
        self.assertEqual([item["id"] for item in found["voices"]], ["lena", "shared"])
        self.assertEqual(found["voices"][1]["models"], ["neutts-mini-1", "pokka-mini"])

        def voices(**entry):
            return [(v["id"], v["language"]) for v in self.stage.configured_voices(self.options(**entry))]

        self.assertEqual(voices(voice={"de": "my-own"}), [("my-own", "de"), ("lena", "de"), ("shared", "en")])
        self.assertEqual(voices(model="pokka-mini", voice={"en": "my-own"}), [("my-own", "en"), ("shared", "en")])
        self.assertEqual(self.stage.configured_voices({"voice": "lena"}), [])  # no address
        self.assertEqual(self.status(model="pokka-mini", language="de"), "unsupported_language")

    def test_the_catalog_belongs_to_one_address(self):
        self.stage.refresh_catalog(self.options())
        other = self.options(base_url="http://10.0.0.9:1")
        self.assertIsNone(self.stage.catalog(other)["fetched_at"])
        self.assertIsNotNone(self.stage.catalog(self.options())["fetched_at"])
        cached = (self.dir / "catalog" / "sonora.json").read_text(encoding="utf-8")
        self.assertNotIn(SECRET, cached)
        self.assertNotIn("127.0.0.1", cached)

    def test_manual_model_ids_stay_usable(self):
        self.speak(model="my-model")
        self.assertEqual(self.body()["model"], "my-model")

    def chain(self, **settings):
        class Local:
            remote = False

            def is_available(self):
                return True

            def synthesize(self, text, output_path, **kwargs):
                Path(output_path).write_bytes(wav())

        chain = [dict(self.options(), stage="sonora", enabled=True, cloud_opt_in=True, timeout=0.2),
                 {"stage": "local", "enabled": True}]
        settings = dict({"local_only": False, "chain": chain, "language": "de"}, **settings)
        provider = VoxProvider(lambda: settings, {"sonora": self.stage, "local": Local()}, cancelled=lambda: False)
        outcome = provider.render(settings, "Geheimer Satz.", "wav", language="de")
        self.assertEqual(outcome.status, "ok")
        return [a["status"] for a in outcome.attempts]

    def test_fallback(self):
        with self.assertLogs(level=logging.DEBUG) as logs:
            logging.getLogger().debug("start")
            self.assertEqual(self.chain(), ["ok"])
            for status, expected in ((429, "rate_limited"), (503, "server_error"), (401, "auth")):
                self.server.route("/v1/audio/speech", b"Geheimer Satz. " + SECRET.encode(), status)
                self.assertEqual(self.chain(), [expected, "ok"])
            self.server.route("/v1/audio/speech", wav(), delay=0.6)
            self.assertEqual(self.chain(), ["timeout", "ok"])
        self.assertNotIn(SECRET, "".join(logs.output))
        self.assertNotIn("Geheimer", "".join(logs.output))
        self.server.requests.clear()
        self.assertEqual(self.chain(local_only=True), ["blocked_local_only", "ok"])
        self.assertEqual(self.server.requests, [])


if __name__ == "__main__":
    unittest.main()
