import io
import os
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

import support  # noqa: F401
import vox
from vox import audio
from vox.provider import VoxProvider


def wav_bytes():
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(bytes(3200))
    return buffer.getvalue()


class Stage:
    def __init__(self, data=None, remote=False, voices=()):
        self.data, self.remote, self.voices, self.seen, self.asked = data, remote, list(voices), [], 0

    def is_available(self):
        return True

    def list_voices(self):
        self.asked += 1
        return self.voices

    def synthesize(self, text, output_path, **kwargs):
        self.seen.append((text, kwargs))
        if isinstance(self.data, Exception):
            raise self.data
        Path(output_path).write_bytes(wav_bytes() if self.data is None else self.data)


class ProviderTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.out = Path(self.dir.name) / "reply.wav"

    def provider(self, stages, **settings):
        settings.setdefault("chain", [{"stage": n, "enabled": True, "cloud_opt_in": True, "voice": f"v-{n}"}
                                      for n in stages])
        return VoxProvider(lambda: settings, stages, cancelled=lambda: False)

    def test_success_passes_text_unchanged_and_own_options(self):
        stage = Stage()
        text = "Am 29.12. kostet es 1.234,50 € <laugh>"
        path = self.provider({"a": stage}, language="de-DE").synthesize(
            text, str(self.out), voice="shared", speed=1.3)
        self.assertEqual(path, str(self.out))
        sent, kwargs = stage.seen[0]
        self.assertEqual((sent, kwargs["options"]["voice"], kwargs["language"], kwargs["speed"]),
                         (text, "v-a", "de", 1.3))
        self.assertTrue(audio.is_valid(self.out.read_bytes(), "wav"))

    def test_invalid_audio_falls_back(self):
        stages = {"bad": Stage(b"<html>error</html>"), "good": Stage()}
        self.provider(stages).synthesize("hi", str(self.out))
        self.assertEqual(self.out.read_bytes(), wav_bytes())

    def test_failure_is_sanitized_and_keeps_the_target(self):
        self.out.write_bytes(b"old")
        with self.assertRaises(RuntimeError) as caught:
            self.provider({"a": Stage(RuntimeError("sk-secret private text"))}).synthesize(
                "private text", str(self.out))
        self.assertEqual(str(caught.exception), "Vox failed: a=error")
        self.assertIsNone(caught.exception.__context__)
        self.assertEqual(self.out.read_bytes(), b"old")
        self.assertEqual([p.name for p in self.out.parent.iterdir()], ["reply.wav"])

    def test_late_stage_cannot_overwrite_the_fallback(self):
        release, finished = threading.Event(), threading.Event()

        class Late(Stage):
            def synthesize(self, text, output_path, **kwargs):
                release.wait(5)
                try:
                    Path(output_path).write_bytes(b"late")
                finally:
                    finished.set()

        chain = [{"stage": "late", "enabled": True, "timeout": 0.05}, {"stage": "good", "enabled": True}]
        self.provider({"late": Late(), "good": Stage()}, chain=chain).synthesize("hi", str(self.out))
        release.set()
        self.assertTrue(finished.wait(2))
        time.sleep(0.05)
        self.assertEqual(self.out.read_bytes(), wav_bytes())

    def test_voices_by_locale_without_remote_discovery(self):
        local = Stage(voices=[{"id": "g", "language": "de-DE"}, {"id": "e", "language": "en-US"},
                              {"id": "f", "language": "fr-FR"}])
        cloud = Stage(remote=True, voices=[{"id": "c", "language": "de"}])
        stages = {"l": local, "c": cloud}
        self.assertEqual([v["id"] for v in self.provider(stages).list_voices("de")], ["g"])
        self.assertEqual(cloud.asked, 0)
        self.assertEqual([v["id"] for v in self.provider(stages).list_voices()], ["g", "e"])
        self.assertEqual([v["id"] for v in self.provider(stages, local_only=False).list_voices("de")], ["g", "c"])

    def test_empty_text_and_other_languages_are_refused(self):
        stage = Stage()
        for text, settings in (("  ", {}), ("salut", {"language": "fr"})):
            with self.assertRaises(ValueError):
                self.provider({"a": stage}, **settings).synthesize(text, str(self.out))
        self.assertEqual(stage.seen, [])

    def test_register_has_no_usable_model_and_reads_config_live(self):
        config, registered = {}, []

        class Context:
            get_config = staticmethod(lambda key, default=None: config.get(key, default))
            register_tts_provider = staticmethod(registered.append)
            register_cli_command = staticmethod(lambda *args: None)

        with mock.patch.dict(os.environ, {"HERMES_HOME": self.dir.name}):
            self.check_registered(Context, config, registered)

    def check_registered(self, Context, config, registered):
        vox.register(Context())
        self.assertEqual((registered[0].name, registered[0].is_available()), ("vox", False))
        config["chain"] = [{"stage": "elevenlabs", "enabled": True}]
        with self.assertRaisesRegex(RuntimeError, "blocked_local_only"):
            registered[0].synthesize("hi", str(self.out))


if __name__ == "__main__":
    unittest.main()
