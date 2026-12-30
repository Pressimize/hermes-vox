"""Adapters against fake vendor modules; signatures and damaged files against the real ones."""

import hashlib
import importlib
import importlib.machinery
import importlib.util
import inspect
import io
import sys
import tempfile
import threading
import types
import unittest
import wave
from pathlib import Path
from unittest import mock

from support import models

audio = importlib.import_module("vox.audio")
decode = importlib.import_module("vox.decode")
engines = importlib.import_module("vox.engines")
german = importlib.import_module("vox.german")
stages = importlib.import_module("vox.stages")


def real(name):
    return importlib.util.find_spec(name) is not None


NUMPY = unittest.skipUnless(real("numpy"), "numpy is not installed")
if real("numpy"):
    import numpy


class Base(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)

    def fake_module(self, name, **attributes):
        """Replace one module only; restoring all of sys.modules would drop numpy."""
        fake = types.ModuleType(name)
        fake.__spec__ = importlib.machinery.ModuleSpec(name, None)
        fake.__dict__.update(attributes)
        original = sys.modules.get(name)
        sys.modules[name] = fake

        def restore():
            sys.modules.pop(name)
            if original is not None:
                sys.modules[name] = original

        self.addCleanup(restore)


class Style:
    def __init__(self, ttl, dp):
        self.ttl, self.dp = ttl, dp


class FakeSupertonic:
    voice_style_names = ["F1", "F2", "F4", "M1"]
    sample_rate = 16000

    def __init__(self, **kwargs):
        self.init, self.calls = kwargs, []
        FakeSupertonic.last = self

    def get_voice_style(self, name):
        value = self.voice_style_names.index(name)
        return Style(numpy.full(2, value, "float32"), numpy.full(2, value, "float32"))

    def synthesize(self, text, **kwargs):
        self.calls.append(dict(kwargs, text=text))
        return numpy.full((1, 16000), 0.2, "float32"), numpy.array([1.0])


class TextTest(unittest.TestCase):
    def test_units_hermes_put_into_english(self):
        self.assertEqual(german.units_to_german("about 64 percent, 21 degrees Celsius"),
                         "etwa 64 Prozent, 21 Grad Celsius")

    def test_tags_only_between_sentences(self):
        self.assertEqual(german.filter_tags("<laugh> Hallo. Das <cough> geht gut. Ende."),
                         "Hallo. <laugh> Das geht gut. Ende.")
        self.assertEqual(german.filter_tags("Ein Satz <sigh>"), "Ein Satz")
        self.assertEqual(german.filter_tags("Eins. <sigh> Zwei.", allowed=()), "Eins. Zwei.")

    def test_chunks_never_start_with_a_tag(self):
        text = " ".join(["Das ist ein Satz. <breath> Und noch einer."] * 10)
        parts = engines.chunks(text, 40)
        self.assertGreater(len(parts), 1)
        self.assertFalse(any(part.startswith("<") for part in parts))
        self.assertEqual(" ".join(parts), text)
        self.assertTrue(all(len(p) <= 80 for p in engines.chunks("x" * 500, 40)))

    @unittest.skipUnless(real("num2words"), "num2words is not installed")
    def test_german_numbers(self):
        for written, spoken in {
            "1,50 € bitte": "ein Euro fünfzig bitte",
            "1.250 Dateien": "eintausendzweihundertfünfzig Dateien",
            "Version 0.21.6": "Version null Punkt einundzwanzig Punkt sechs",
            "der 3.10.2026": "der dritte Oktober zweitausendsechsundzwanzig",
            "-5 und 3,5": "minus 5 und drei Komma fünf",
            "64 GB um 14:30": "64 Gigabyte um 14:30",
        }.items():
            with self.subTest(written):
                self.assertEqual(german.spell_numbers(written), spoken)

    def test_speed_and_ranges(self):
        self.assertEqual(engines.pick_speed(1.3, {"speed": 1.1}, 1.0), 1.3)
        self.assertEqual(engines.pick_speed(None, {"speed": 9}, 1.0), 2.0)
        self.assertEqual(engines.pick_speed(None, {"speed": "fast"}, 1.05), 1.05)
        for _ in range(20):
            self.assertTrue(1.05 <= engines.pick_speed(None, {"speed": [1.2, 1.05]}, 1.0) <= 1.2)


@NUMPY
class SupertonicTest(Base):
    def setUp(self):
        super().setUp()
        self.fake_module("supertonic", TTS=FakeSupertonic)
        self.engine = engines.Supertonic(self.work, 2)

    def speak(self, text="Hello. Bye.", language="en", options=None, **extra):
        return self.engine.synthesize(text, language=language, speed=extra.get("speed"), options=options or {},
                                      timeout=5, cancel=extra.get("cancel"))

    def test_loads_without_downloading(self):
        self.assertEqual((FakeSupertonic.last.init["auto_download"], FakeSupertonic.last.init["model_dir"],
                          FakeSupertonic.last.init["intra_op_num_threads"]), (False, self.work, 2))

    def test_language_voice_blend_and_steps(self):
        samples, rate = self.speak(options={"blend": {"F2": 3, "F4": 1}, "steps": 16}, speed=1.1)
        call = FakeSupertonic.last.calls[-1]
        self.assertEqual((rate, len(samples), call["lang"], call["speed"], call["total_steps"]),
                         (16000, 16000, "en", 1.1, 16))
        self.assertAlmostEqual(float(call["voice_style"].ttl[0]), 0.75 * 1 + 0.25 * 2)
        self.speak(language=None)
        self.assertEqual(FakeSupertonic.last.calls[-1]["lang"], "na")

    def test_bad_voice_or_blend(self):
        for options in ({"voice": "../x"}, {"blend": {"F2": -1}}, {"blend": {"F2": 0}}, {"blend": "F2"}):
            with self.assertRaises(ValueError):
                self.speak(options=options)

    @unittest.skipUnless(real("num2words"), "num2words is not installed")
    def test_german_text_is_prepared(self):
        self.speak("Es sind 2000 Dateien. <laugh> 5 percent.", "de")
        self.assertEqual(FakeSupertonic.last.calls[-1]["text"], "Es sind zweitausend Dateien. <laugh> 5 Prozent.")

    def test_cancel(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(TimeoutError):
            self.speak(cancel=cancel)


@NUMPY
class PiperTest(Base):
    def installed_sherpa(self, version):
        patch = mock.patch.object(engines.importlib.metadata, "version", lambda name: version)
        patch.start()
        self.addCleanup(patch.stop)

    def test_sherpa_without_espeak_is_reported_missing(self):
        self.fake_module("sherpa_onnx")
        self.fake_module("numpy")
        self.installed_sherpa("2.0.4")
        self.assertEqual(engines.missing("piper"), ["sherpa-onnx<2"])
        with self.assertRaisesRegex(RuntimeError, "sherpa-onnx<2"):
            engines.Piper(self.work, 1)
        self.installed_sherpa("1.13.8")
        self.assertEqual(engines.missing("piper"), [])

    def test_voice_files_and_text(self):
        self.installed_sherpa("1.13.8")
        made, spoken = {}, []

        class Config:
            def __init__(self, **kwargs):
                pass

            def validate(self):
                return True

        def vits(**kwargs):
            made.update(kwargs)

        class Tts:
            def __init__(self, config):
                pass

            def generate(self, text, sid, speed):
                spoken.append(text)
                return types.SimpleNamespace(samples=[0.2] * 100, sample_rate=100)

        self.fake_module("sherpa_onnx", OfflineTts=Tts, OfflineTtsConfig=Config, OfflineTtsModelConfig=Config,
                         OfflineTtsVitsModelConfig=vits)
        with self.assertRaises(FileNotFoundError):
            engines.Piper(self.work, 1)
        (self.work / "de_DE-x.onnx").write_bytes(b"x")
        samples, rate = engines.Piper(self.work, 1).synthesize(
            "Gut. <laugh> 5 percent.", language="de", speed=None, options={}, timeout=5, cancel=None)
        self.assertEqual((spoken, rate, len(samples)), (["Gut. 5 Prozent."], 100, 100))
        self.assertEqual(Path(made["model"]).name, "de_DE-x.onnx")


@NUMPY
class WriteTest(Base):
    def samples(self):
        return numpy.sin(numpy.arange(22050) / 8).astype("float32") * 0.3

    def test_wav(self):
        path = str(self.work / "a.wav")
        engines.write_audio(path, self.samples(), 22050, 5)
        self.assertTrue(audio.is_valid(Path(path).read_bytes(), "wav"))

    def test_compressed_formats_pass_the_output_check(self):
        if not decode.find_ffmpeg():
            self.skipTest("ffmpeg not found")
        for fmt in ("ogg", "mp3", "flac"):
            path = str(self.work / f"a.{fmt}")
            engines.write_audio(path, self.samples(), 22050, 20)
            self.assertTrue(audio.is_valid(Path(path).read_bytes(), fmt), fmt)


@NUMPY
class StageTest(Base):
    def setUp(self):
        super().setUp()
        catalog = models.load_catalog()
        ids = ("supertonic/3", "piper/de_DE-thorsten-medium", "piper/en_US-ljspeech-medium")
        files = {"voice_styles/F1.json": b"{}", "voice_styles/M1.json": b"{}"}
        self.catalog = {i: dict(catalog[i], archive=False, required=[], files=[
            {"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            for name, data in files.items()]) for i in ids}
        self.store = models.Store(self.work / "store", self.catalog)
        for model_id in ids:
            self.store.download(model_id, accept_license=True,
                                opener=lambda url, timeout: io.BytesIO(b"{}"))
        self.used = used = []

        class Engine:
            def __init__(self, folder, threads):
                self.folder = folder

            def synthesize(self, text, *, language, **kwargs):
                used.append((self.folder.name, language))
                return numpy.full(1600, 0.2, "float32"), 16000

        patch = mock.patch.dict(engines.ENGINES, {"piper": Engine, "supertonic": Engine})
        patch.start()
        self.addCleanup(patch.stop)
        missing = mock.patch.object(engines, "missing", lambda family: [])
        missing.start()
        self.addCleanup(missing.stop)

    def activate(self, *ids):
        for model_id in ids:
            self.store.activate(model_id, lambda *a: {})

    def speak(self, family, language):
        path = str(self.work / "out.wav")
        stages.LocalStage(family, lambda: self.store).synthesize("hi", path, language=language)
        with wave.open(path) as wav:
            self.assertEqual(wav.getnframes(), 1600)

    def test_piper_has_one_voice_per_language(self):
        stage = stages.LocalStage("piper", lambda: self.store)
        self.assertEqual((stage.is_available(), stage.list_voices()), (False, []))
        self.activate("piper/en_US-ljspeech-medium")
        self.speak("piper", None)
        with self.assertRaises(models.ModelError):
            self.speak("piper", "de")
        self.activate("piper/de_DE-thorsten-medium")
        for language in (None, "de", "en"):
            self.speak("piper", language)
        self.assertEqual([language for _, language in self.used], ["en", "de", "de", "en"])
        self.assertEqual([(v["language"], v["id"]) for v in stage.list_voices()],
                         [("de", "de_DE-thorsten-medium"), ("en", "en_US-ljspeech-medium")])

    def test_supertonic_speaks_both_languages(self):
        self.activate("supertonic/3")
        self.speak("supertonic", "de")
        self.speak("supertonic", None)
        self.assertEqual([language for _, language in self.used], ["de", None])
        voices = stages.LocalStage("supertonic", lambda: self.store).list_voices()
        self.assertEqual([(v["language"], v["id"]) for v in voices],
                         [("de", "F1"), ("de", "M1"), ("en", "F1"), ("en", "M1")])

    def test_damaged_files_fail_the_stage(self):
        self.activate("supertonic/3")
        (self.store.path("supertonic/3") / "voice_styles/F1.json").write_bytes(b"[]")
        with self.assertRaisesRegex(models.ModelError, "damaged"):
            self.speak("supertonic", "de")


class RealLibraryTest(unittest.TestCase):
    """No weights: only that our calls match the installed API and junk is rejected cleanly."""

    def damaged(self, model_id):
        meta = models.load_catalog()[model_id]
        with tempfile.TemporaryDirectory() as work:
            names = [item["path"] for item in meta["files"]] if not meta.get("archive") else \
                ["voice.onnx", "tokens.txt", "espeak-ng-data/phontab"]
            for name in names:
                Path(work, name).parent.mkdir(parents=True, exist_ok=True)
                Path(work, name).write_bytes(b"not a model")
            with self.assertRaisesRegex(models.ModelError, "model check failed"):
                models.run_worker(model_id, Path(work), meta, timeout=120)

    @unittest.skipUnless(real("supertonic"), "supertonic is not installed")
    def test_supertonic(self):
        from supertonic import TTS
        from supertonic.core import Style as RealStyle

        inspect.signature(TTS.__init__).bind(None, model="supertonic-3", model_dir=Path("m"), auto_download=False,
                                             intra_op_num_threads=1, inter_op_num_threads=1)
        inspect.signature(TTS.synthesize).bind(
            None, "a", voice_style=None, total_steps=8, speed=1.0, lang="de")
        inspect.signature(RealStyle.__init__).bind(None, None, None)
        self.damaged("supertonic/3")

    @unittest.skipUnless(real("sherpa_onnx"), "sherpa-onnx is not installed")
    def test_piper(self):
        import sherpa_onnx

        config = sherpa_onnx.OfflineTtsConfig(model=sherpa_onnx.OfflineTtsModelConfig(
            vits=sherpa_onnx.OfflineTtsVitsModelConfig(model="m", tokens="t", data_dir="d"),
            num_threads=1, provider="cpu"))
        self.assertFalse(config.validate())
        self.assertTrue(hasattr(sherpa_onnx.OfflineTts, "generate"))
        self.damaged("piper/de_DE-thorsten-medium")


@NUMPY
class OfflineCheckTest(Base):
    """The real worker process with a stand-in engine package: smoke test, bench and no network."""

    def run_check(self, level="0.2", connect=False, args=None):
        package = self.work / "site" / "supertonic"
        package.mkdir(parents=True, exist_ok=True)
        (package / "__init__.py").write_text(
            "import socket, numpy\n"
            "class TTS:\n"
            "    voice_style_names = ['F1']\n"
            "    sample_rate = 100\n"
            "    def __init__(self, **k):\n" +
            ("        socket.create_connection(('example.invalid', 443))\n" if connect else "        pass\n") +
            "    def get_voice_style(self, name):\n        return None\n"
            "    def synthesize(self, text, **k):\n"
            f"        return numpy.full((1, 100), {level}, 'float32'), None\n",
            encoding="utf-8")
        (package.parent / "num2words.py").write_text("def num2words(*a, **k):\n    return 'x'\n", encoding="utf-8")
        sys.path.insert(0, str(package.parent))
        self.addCleanup(sys.path.remove, str(package.parent))
        meta = models.load_catalog()["supertonic/3"]
        return models.run_worker("supertonic/3", self.work, meta, args=args, timeout=120)

    def test_smoke_test_and_bench(self):
        self.assertIn("peak_rss_bytes", self.run_check())
        report = self.run_check(args={"bench": True, "language": "en"})
        self.assertEqual(report["seconds_audio"], 1.0)
        self.assertIn("real_time_factor", report)

    def test_silent_output_fails(self):
        with self.assertRaisesRegex(models.ModelError, "no audible speech"):
            self.run_check(level="0.0")

    def test_the_network_is_refused(self):
        with self.assertRaisesRegex(models.ModelError, "network access is disabled"):
            self.run_check(connect=True)


if __name__ == "__main__":
    unittest.main()
