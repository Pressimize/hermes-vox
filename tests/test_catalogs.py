"""Catalogs with offline vendor fixtures. Nothing here reaches a network."""

import importlib
import importlib.machinery
import json
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from cloud_support import SECRET, Reply, profile
from support import plugin

catalogs = importlib.import_module(plugin.__name__ + ".catalogs")
routing = importlib.import_module(plugin.__name__ + ".routing")


class Vendor:
    """Answers by URL prefix; a list of replies is used up in order. Anything else fails the test."""

    def __init__(self, replies=()):
        self.replies, self.requests = dict(replies), []

    def open(self, request, timeout=None):
        self.requests.append(request)
        for prefix, reply in sorted(self.replies.items(), key=lambda item: -len(item[0])):
            if request.full_url.startswith(prefix):
                if isinstance(reply, list):
                    reply = reply.pop(0) if len(reply) > 1 else reply[0]
                if isinstance(reply, BaseException):
                    raise reply
                return Reply(reply if isinstance(reply, bytes) else json.dumps(reply).encode())
        raise AssertionError(f"unexpected request to {request.full_url}")

    def urls(self):
        return [request.full_url for request in self.requests]


class CatalogCase(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.folder = Path(work.name)

    def stage(self, cls, replies=(), folder=None):
        self.vendor = Vendor(replies)
        return cls(self.vendor, cache=catalogs.Cache(lambda: folder or self.folder))

    @staticmethod
    def ids(stage, kind="models", options=None):
        return [item["id"] for item in stage.catalog(options)[kind]]

    @staticmethod
    def record(stage, model_id):
        return next(item for item in stage.catalog()["models"] if item["id"] == model_id)


cloud_tts = importlib.import_module("vox.cloud_tts")
KEYS = {"ELEVENLABS_API_KEY": SECRET, "MISTRAL_API_KEY": SECRET, "OPENROUTER_API_KEY": SECRET,
        "FISH_API_KEY": SECRET}
ELEVEN = "https://api.elevenlabs.io/"


def eleven_replies():
    def model(model_id, codes, tts=True):
        return {"model_id": model_id, "name": model_id, "can_do_text_to_speech": tts,
                "languages": [{"language_id": code} for code in codes]}

    def voice(voice_id, codes, category="premade"):
        return {"voice_id": voice_id, "name": voice_id.upper(), "category": category,
                "verified_languages": [{"language": code} for code in codes]}

    return {
        ELEVEN + "v1/models": [[
            model("eleven_future_v9", ["de", "en"]), model("eleven_flash_v2", ["en"]),
            model("eleven_japanese", ["ja"]), model("eleven_sts", ["de"], tts=False),
            model("../evil id", ["de"])]],
        ELEVEN + "v2/voices": [
            {"voices": [voice("german", ["de"]), voice("english", ["en"])], "has_more": True,
             "next_page_token": "p2&x=1"},
            {"voices": [voice("mine", [], "cloned"), voice("french", ["fr"])], "has_more": False,
             "next_page_token": None}],
    }


class CatalogTest(CatalogCase):
    def setUp(self):
        super().setUp()
        profile(self, **KEYS)

    def eleven(self):
        stage = self.stage(cloud_tts.ElevenLabs, eleven_replies())
        stage.refresh_catalog(force=True)
        return stage

    def test_nothing_is_fetched_until_a_refresh(self):
        stage = self.stage(cloud_tts.ElevenLabs)
        view = stage.catalog()
        self.assertIsNone(view["fetched_at"])
        self.assertIn("eleven_multilingual_v2", [m["id"] for m in view["models"]])
        self.assertEqual(stage.info("eleven_turbo_v2_5")["deprecated"], True)
        with self.assertRaises(routing.StageError):
            stage.info("eleven_future_v9")
        self.assertEqual(self.vendor.requests, [])

    def test_elevenlabs_models_and_paged_account_voices(self):
        stage = self.eleven()
        ids = self.ids(stage)
        self.assertEqual(ids[0], "eleven_multilingual_v2")
        for wanted in ("eleven_future_v9", "eleven_flash_v2", "eleven_turbo_v2_5"):
            self.assertIn(wanted, ids)
        for unwanted in ("eleven_japanese", "eleven_sts", "../evil id"):
            self.assertNotIn(unwanted, ids)
        self.assertIn("Ersatz", self.record(stage, "eleven_turbo_v2_5")["note"])
        self.assertFalse(self.record(stage, "eleven_multilingual_v2")["listed"])
        self.assertEqual(self.ids(stage, "voices"), ["english", "german", "mine"])
        self.assertIn("next_page_token=p2%26x%3D1", self.vendor.urls()[-1])
        self.assertTrue(all(url.startswith(ELEVEN) for url in self.vendor.urls()))
        self.assertEqual({r.get_method() for r in self.vendor.requests}, {"GET"})

    def test_new_model_is_usable_and_language_is_checked(self):
        stage = self.eleven()
        self.assertEqual(stage.info("eleven_future_v9", "de")["id"], "eleven_future_v9")
        with self.assertRaises(routing.StageError) as raised:
            stage.info("eleven_flash_v2", "de")
        self.assertEqual(raised.exception.status, "unsupported_language")
        with self.assertRaises(routing.StageError):
            stage.info("eleven_sts", "de")

    def test_cache_belongs_to_key_and_profile_and_holds_no_key(self):
        self.eleven()
        content = (self.folder / "elevenlabs.json").read_text(encoding="utf-8")
        self.assertNotIn(SECRET, content)
        other = self.stage(cloud_tts.ElevenLabs, folder=self.folder / "other-profile")
        self.assertNotIn("eleven_future_v9", self.ids(other))
        profile(self, ELEVENLABS_API_KEY="another-key")
        same_folder = self.stage(cloud_tts.ElevenLabs)
        self.assertNotIn("eleven_future_v9", self.ids(same_folder))
        self.assertEqual(self.ids(same_folder, "voices"), [])

    def test_ttl_manual_refresh_and_failures_keep_the_old_list(self):
        stage = self.eleven()
        sent = len(self.vendor.requests)
        stage.refresh_catalog()
        self.assertEqual(len(self.vendor.requests), sent)  # still fresh
        later = time.time() + catalogs.TTL + 60
        with mock.patch.object(catalogs.time, "time", return_value=later):
            self.assertTrue(stage.catalog()["stale"])
            self.assertIn("eleven_future_v9", self.ids(stage))  # expired entries still validate
        self.vendor.replies = {ELEVEN: b"<html>" + SECRET.encode()}
        with self.assertRaises(routing.StageError) as raised:
            stage.refresh_catalog(force=True)
        self.assertEqual(raised.exception.status, "bad_response")
        self.assertNotIn(SECRET, str(raised.exception))
        self.assertIn("eleven_future_v9", self.ids(stage))

    def test_damaged_cache_is_ignored(self):
        stage = self.eleven()
        (self.folder / "elevenlabs.json").write_text('{"salt": 1', encoding="utf-8")
        self.assertIsNone(stage.catalog()["fetched_at"])

    def test_pagination_stops_on_a_repeated_cursor_and_at_the_page_limit(self):
        client = catalogs.Client(lambda *args: b"{}")
        self.assertEqual(client.pages(lambda cursor: ([1], "same")), [1, 1])
        self.assertTrue(client.truncated)
        endless = iter(range(1, 10000))
        self.assertEqual(len(client.pages(lambda cursor: ([1], next(endless)))), catalogs.MAX_PAGES)

    def test_mistral_voices_models_and_retirement(self):
        stage = self.stage(cloud_tts.Mistral, {
            "https://api.mistral.ai/v2/audio/voices": [
                {"data": [{"id": "v-de", "name": "Eigene", "languages": ["de_de"], "type": "custom"}],
                 "next_page_token": "n"},
                {"data": [{"id": "v-fr", "name": "Fr", "languages": ["fr"], "type": "preset"}]}],
            "https://api.mistral.ai/v1/models": {"data": [
                {"id": "voxtral-tts-new", "capabilities": {"audio_speech": True}},
                {"id": "voxtral-tts-old", "capabilities": {"audio_speech": True},
                 "deprecation": "2027-04-30T00:00:00Z", "deprecation_replacement_model": "voxtral-tts-new"},
                {"id": "mistral-large", "capabilities": {"completion_chat": True}}]}})
        stage.refresh_catalog()
        self.assertIn("voxtral-tts-new", self.ids(stage))
        self.assertNotIn("mistral-large", self.ids(stage))
        self.assertIn("2027-04-30", self.record(stage, "voxtral-tts-old")["note"])
        self.assertEqual(self.ids(stage, "voices"), ["voice_481", "voice_447", "v-de"])
        self.assertTrue(next(v for v in stage.catalog()["voices"] if v["id"] == "v-de")["account"])

    def openrouter(self):
        def model(model_id, voices, expiry=None):
            return {"id": model_id, "name": model_id, "supported_voices": voices, "expiration_date": expiry}

        def details(model_id, formats=("mp3",), **extra):
            return {"id": model_id, "output_modalities": [{"type": "speech", "supported_parameters": {
                "response_format": {"values": list(formats)}, **extra}}]}

        stage = self.stage(cloud_tts.OpenRouter, {
            "https://openrouter.ai/api/v1/models?": {"data": [
                model("new/tts", ["de-DE-Anna", "fr-FR-Paul", "flux-bo-en", "nova"], "2027-01-31"),
                model("pcm/only", ["a"])]},
            "https://openrouter.ai/api/v1/audio/speech/models": {"data": [
                details("new/tts", speed={"type": "range", "min": 0.25, "max": 4}),
                details("pcm/only", formats=("pcm",))]}})
        stage.refresh_catalog()
        return stage

    def test_openrouter_public_lists_without_the_key(self):
        stage = self.openrouter()
        self.assertFalse(any(r.has_header("Authorization") for r in self.vendor.requests))
        record = self.record(stage, "new/tts")
        self.assertEqual(record["voices"], ["de-DE-Anna", "flux-bo-en", "nova"])
        self.assertEqual(record["speed"], [0.25, 4])
        self.assertTrue(record["deprecated"])
        self.assertNotIn("pcm/only", self.ids(stage))
        entry = {"stage": "openrouter", "model": "new/tts", "voice": "nova"}
        with mock.patch.object(cloud_tts, "find_ffmpeg", return_value="ffmpeg"):
            voices = stage.configured_voices(entry)
            self.assertIn({"id": "de-DE-Anna", "name": "de-DE-Anna", "language": "de"}, voices)
            self.assertNotIn({"id": "de-DE-Anna", "name": "de-DE-Anna", "language": "en"}, voices)
            with self.assertRaises(routing.StageError) as raised:
                stage.synthesize("Hallo.", str(self.folder / "a.mp3"), language="de",
                                 options=dict(entry, voice="unknown"))
        self.assertEqual(raised.exception.status, "unsupported_voice")

    def test_a_new_openrouter_model_is_synthesized(self):
        stage = self.openrouter()
        self.vendor.replies = {"https://openrouter.ai/api/v1/audio/speech": b"ID3audio"}
        with mock.patch.object(cloud_tts, "find_ffmpeg", return_value="ffmpeg"):
            stage.synthesize("Hallo.", str(self.folder / "a.mp3"), language="de", speed=3.0,
                             options={"model": "new/tts", "voice": "nova"})
        body = json.loads(self.vendor.requests[-1].data)
        self.assertEqual((body["model"], body["speed"]), ("new/tts", 3.0))

    def test_fish_account_voices_and_one_public_page_per_language(self):
        def voice(voice_id, codes, **extra):
            return dict({"_id": voice_id, "title": voice_id, "type": "tts", "state": "trained",
                         "languages": codes}, **extra)

        stage = self.stage(cloud_tts.FishAudio, {
            "https://api.fish.audio/model?self=true": [
                {"items": [voice("mine", ["de"])], "has_more": True},
                {"items": [voice("untrained", ["de"], state="training"), voice("sing", ["de"], type="svc")],
                 "has_more": False}],
            "https://api.fish.audio/model?language=de": {"items": [voice("popular", ["de"])], "has_more": True},
            "https://api.fish.audio/model?language=en": {"items": [voice("public-en", ["en"])]}})
        stage.refresh_catalog()
        self.assertEqual(self.ids(stage, "voices"), ["mine", "popular", "public-en"])
        self.assertEqual(len(self.vendor.requests), 4)
        self.assertEqual(stage.catalog()["discovery"], ["voices"])

    def test_edge_voices_only_through_the_proxy(self):
        seen = []

        async def list_voices(*, proxy=None):
            seen.append(proxy)
            return [{"ShortName": "de-AT-IngridNeural", "Locale": "de-AT"},
                    {"ShortName": "fr-FR-HenriNeural", "Locale": "fr-FR"},
                    {"ShortName": "en-GB-OldNeural", "Locale": "en-GB", "Status": "Deprecated"}]

        fake = types.ModuleType("edge_tts")
        fake.list_voices = list_voices
        fake.__spec__ = importlib.machinery.ModuleSpec("edge_tts", None)
        with mock.patch.dict(sys.modules, {"edge_tts": fake}):
            stage = self.stage(cloud_tts.Edge)
            with self.assertRaises(routing.StageError) as raised:
                stage.refresh_catalog()
            self.assertEqual((raised.exception.status, seen), ("no_proxy", []))
            entry = {"proxy": "http://user:pw@proxy:3128"}
            stage.refresh_catalog(entry)
        self.assertEqual(seen, [entry["proxy"]])
        ids = self.ids(stage, "voices", entry)
        self.assertIn("de-AT-IngridNeural", ids)
        self.assertNotIn("fr-FR-HenriNeural", ids)
        self.assertNotIn("pw@", (self.folder / "edge.json").read_text(encoding="utf-8"))
        self.assertNotIn("de-AT-IngridNeural", self.ids(stage, "voices", {"proxy": "http://elsewhere:1"}))


if __name__ == "__main__":
    unittest.main()
