"""Dashboard backend with fake stages and fake models in a throwaway HERMES_HOME. No network.

Needs an installed Hermes (``PYTHONPATH`` set to ``hermes-agent``), FastAPI and httpx; skipped without.
Authentication and ``?profile=`` scoping are Hermes' own and are not part of these tests.
This file is identical in hermes-verba and hermes-vox.
"""

import copy
import hashlib
import importlib.util
import io
import json
import logging
import os
import struct
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

from server_support import FakeServer

ROOT = Path(__file__).resolve().parents[1]

try:
    import hermes_yaml
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import hermes_cli.config  # noqa: F401

    _spec = importlib.util.spec_from_file_location("dashboard_api_under_test", ROOT / "dashboard" / "plugin_api.py")
    api = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(api)
except ImportError as error:  # plain Python without Hermes
    api, _missing = None, str(error)
else:
    _missing = ""

CANARY = "canary-SECRET-5c1d"


def wav():
    out = io.BytesIO()
    with wave.open(out, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(struct.pack("<h", 3000) * 3200)
    return out.getvalue()


class FakeStage:
    def __init__(self, remote):
        self.remote, self.calls = remote, []

    def is_available(self):
        return True

    def transcribe(self, path, **kwargs):
        self.calls.append(kwargs)
        return "synthetic transcript"

    def synthesize(self, text, output_path, **kwargs):
        self.calls.append(kwargs)
        Path(output_path).write_bytes(wav())


@unittest.skipIf(api is None, f"needs Hermes, FastAPI and httpx: {_missing}")
class DashboardTest(unittest.TestCase):
    def setUp(self):
        self.verba = api.NAME == "verba"
        self.cloud, self.local = ("groq", "faster-whisper") if self.verba else ("elevenlabs", "piper")
        self.other = "mistral"
        self.key = api.plugin.STAGES[self.cloud].key_name
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.home = Path(work.name) / "a"
        self.home.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.endswith(("_API_KEY", "_PROXY"))}
        patcher = mock.patch.dict(os.environ, dict(env, HERMES_HOME=str(self.home)), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        app = FastAPI()
        app.include_router(api.router)
        self.client = TestClient(app)
        api._jobs = api.Jobs()
        self.logs = io.StringIO()
        handler = logging.StreamHandler(self.logs)
        logging.getLogger().addHandler(handler)
        level = logging.getLogger().level
        logging.getLogger().setLevel(logging.DEBUG)
        self.addCleanup(logging.getLogger().setLevel, level)
        self.addCleanup(logging.getLogger().removeHandler, handler)

    # -- helpers --------------------------------------------------------------

    def config(self, value=None):
        path = self.home / "config.yaml"
        if value is not None:
            path.write_text(hermes_yaml.safe_dump(value), encoding="utf-8")
        return hermes_yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}

    def settings(self):
        return self.config()["plugins"]["entries"][api.NAME]["settings"]

    def state(self):
        response = self.client.get("/state")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def entry(self, stage, index=None, **extra):
        return dict({"source_index": index, "stage": stage, "enabled": True, "cloud_opt_in": False,
                     "options": {}}, **extra)

    def save(self, chain, globals_=None, confirm=(), revision=None):
        return self.client.put("/settings", json={
            "revision": revision or self.state()["revision"], "chain": chain,
            "globals": globals_ or {"local_only": True}, "confirm_remote": list(confirm)})

    def seed(self, chain, **settings):
        self.config({"plugins": {"entries": {api.NAME: {"settings": dict(settings, chain=chain)}}}})

    # -- catalogs --------------------------------------------------------------

    def vendor(self, model_id):
        """A fake Mistral that lists *model_id*; returns the requested URLs."""
        asked = []

        class Vendor:
            def open(_, request, timeout=None):
                asked.append(request.full_url)
                body = {"data": [] if "voices" in request.full_url else [
                    {"id": model_id, "capabilities": {"audio_speech": True, "audio_transcription": True}}]}
                reply = io.BytesIO(json.dumps(body).encode())
                reply.length = 0
                return reply

        patcher = mock.patch.object(api.cloud, "default_opener", Vendor)
        patcher.start()
        self.addCleanup(patcher.stop)
        return asked

    def refresh(self, stage="mistral", **params):
        return self.client.post(f"/catalog/{stage}", json={"refresh": True}, **params)

    def test_catalog_is_fetched_only_for_a_saved_opted_in_stage(self):
        asked = self.vendor("voxtral-next")
        os.environ["MISTRAL_API_KEY"] = CANARY
        for settings, chain in (({}, []),
                                ({"local_only": False}, [{"stage": "mistral", "enabled": True}]),
                                ({}, [{"stage": "mistral", "enabled": True, "cloud_opt_in": True}])):
            self.seed(chain, **settings)
            response = self.refresh()
            self.assertEqual((response.status_code, response.json()["code"]), (409, "needs_opt_in"), response.text)
            self.state()
        self.assertEqual(asked, [])
        self.assertEqual(self.refresh(self.local).status_code, 404)
        self.assertEqual(self.refresh("nonsense").status_code, 404)

    def test_a_discovered_model_can_be_saved_and_the_key_stays_secret(self):
        self.vendor("voxtral-next")
        os.environ["MISTRAL_API_KEY"] = CANARY
        opted = [{"stage": "mistral", "enabled": True, "cloud_opt_in": True}]
        self.seed(opted, local_only=False)
        chosen = self.entry("mistral", 0, cloud_opt_in=True, options={"model": "voxtral-next"})
        self.assertEqual(self.save([chosen], {"local_only": False}, ["mistral"]).status_code, 422)
        self.assertEqual(self.refresh().json(), {"error": ""})
        response = self.client.get("/state")
        self.assertNotIn(CANARY, response.text)
        stage = next(s for s in response.json()["stages"] if s["name"] == "mistral")
        self.assertIn("voxtral-next", [m["id"] for m in stage["catalog"]["models"]])
        saved = self.save([chosen], {"local_only": False}, ["mistral"])
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(self.settings()["chain"][0]["model"], "voxtral-next")
        # After a key change the list is gone, but what was saved stays savable.
        os.environ["MISTRAL_API_KEY"] = "another"
        again = self.save([dict(chosen, timeout=20)], {"local_only": False}, ["mistral"])
        self.assertEqual(again.status_code, 200, again.text)
        self.assertNotIn(CANARY, self.logs.getvalue())

    def test_a_refresh_without_a_key_reports_a_status_word(self):
        asked = self.vendor("voxtral-next")
        self.seed([{"stage": "mistral", "enabled": True, "cloud_opt_in": True}], local_only=False)
        self.assertEqual(self.refresh().json(), {"error": "no_key"})
        self.assertEqual(asked, [])

    # -- state, redaction, keys ------------------------------------------------

    def test_defaults_are_local_and_nothing_is_enabled(self):
        state = self.state()
        self.assertTrue(state["globals"]["local_only"])
        self.assertEqual(state["chain"], [])
        self.assertEqual([s["name"] for s in state["stages"]], list(api.spec.STAGES))
        self.assertFalse(any(key["set"] for key in state["keys"]))

    def test_state_never_carries_keys_or_unmanaged_options(self):
        self.seed([{"stage": self.cloud, "enabled": True, "proxy": f"http://user:{CANARY}@proxy:1", "other": CANARY}])
        (self.home / ".env").write_text(f"{self.key}={CANARY}\n", encoding="utf-8")
        os.environ[self.key] = CANARY
        response = self.client.get("/state")
        self.assertNotIn(CANARY, response.text)
        self.assertTrue(response.json()["chain"][0]["proxy_configured"])
        self.assertTrue(next(k for k in response.json()["keys"] if k["name"] == self.key)["set"])

    def test_keys_are_write_only(self):
        response = self.client.put(f"/keys/{self.key}", json={"value": CANARY})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(CANARY, response.text)
        self.assertIn(CANARY, (self.home / ".env").read_text(encoding="utf-8"))
        self.assertNotIn(CANARY, self.client.get("/state").text)
        self.assertNotIn(CANARY, self.client.get(f"/keys/{self.key}").text)
        self.assertEqual(self.client.delete(f"/keys/{self.key}").json(), {"name": self.key, "set": False})
        self.assertNotIn(CANARY, (self.home / ".env").read_text(encoding="utf-8"))
        self.assertNotIn(CANARY, self.logs.getvalue())

    def test_bad_key_requests_are_refused_without_echo(self):
        for name, kwargs, status in (
                ("PATH", {"json": {"value": CANARY}}, 404),
                (self.key, {"json": {"value": f"{CANARY}\nOTHER=1"}}, 422),
                (self.key, {"json": {"value": ""}}, 422),
                (self.key, {"json": {"value": [CANARY]}}, 422),
                (self.key, {"json": [CANARY]}, 400),
                (self.key, {"content": f"{{{CANARY}", "headers": {"Content-Type": "application/json"}}, 400),
                (self.key, {"data": {"value": CANARY}}, 415),
                (self.key, {"json": {"value": CANARY * 4000}}, 413)):
            response = self.client.put(f"/keys/{name}", **kwargs)
            self.assertEqual(response.status_code, status, response.text)
            self.assertNotIn(CANARY, response.text)
        self.assertFalse((self.home / ".env").exists())
        self.assertNotIn(CANARY, self.logs.getvalue())

    # -- saving ------------------------------------------------------------

    def test_order_and_options_persist_and_unknown_content_survives(self):
        self.seed([{"stage": self.cloud, "enabled": False, "proxy": "http://p:1", "future": 7},
                   {"stage": "from-a-newer-version", "enabled": False, "x": 1}])
        response = self.save([self.entry("from-a-newer-version", 1, enabled=True),
                              self.entry(self.local, options={"cpu_threads": 2}),
                              self.entry(self.cloud, 0, enabled=False, timeout=12)])
        self.assertEqual(response.status_code, 200, response.text)
        chain = self.settings()["chain"]
        self.assertEqual([e["stage"] for e in chain], ["from-a-newer-version", self.local, self.cloud])
        self.assertEqual(chain[0], {"stage": "from-a-newer-version", "enabled": False, "x": 1})
        self.assertEqual(chain[1], {"stage": self.local, "enabled": True, "cpu_threads": 2})
        self.assertEqual(chain[2]["proxy"], "http://p:1")
        self.assertEqual((chain[2]["future"], chain[2]["timeout"]), (7, 12))
        self.assertEqual([e["stage"] for e in response.json()["chain"]], [e["stage"] for e in chain])

    def test_save_leaves_other_config_alone(self):
        self.config({"model": {"default": "x"}, "plugins": {"enabled": [api.NAME], "entries": {"other": {"a": 1}}},
                     api.spec.SECTION: {"provider": "local"}})
        self.assertEqual(self.save([self.entry(self.local)]).status_code, 200)
        config = self.config()
        self.assertEqual(config["model"], {"default": "x"})
        self.assertEqual(config["plugins"]["enabled"], [api.NAME])
        self.assertEqual(config["plugins"]["entries"]["other"], {"a": 1})
        self.assertEqual(config[api.spec.SECTION]["provider"], "local")

    def test_invalid_input_changes_nothing(self):
        self.assertEqual(self.save([self.entry(self.local)]).status_code, 200)
        before = (self.home / "config.yaml").read_bytes()
        bad = [self.entry("nope"), self.entry(self.local, options={"proxy": "http://x"}),
               self.entry(self.local, options={"cpu_threads": 1000}), self.entry(self.local, enabled="yes"),
               self.entry(self.local, timeout=-1)]
        if self.verba:
            bad += [self.entry(self.local, options={"beam_size": 2.5}), self.entry("groq", options={"model": "gpt"})]
        else:
            bad += [self.entry("edge", options={"voice": {"de": "en-US-AriaNeural"}}),
                    self.entry("supertonic", options={"blend": {"Z9": 1}}),
                    self.entry("supertonic", options={"blend": {"F1": 0}}),
                    self.entry("supertonic", options={"speed": [1, 9]}),
                    self.entry("elevenlabs", options={"voice": "../x"})]
        for entry in bad:
            response = self.save([self.entry(self.local), entry])
            self.assertEqual(response.status_code, 422, f"{entry}: {response.text}")
        self.assertEqual((self.home / "config.yaml").read_bytes(), before)

    def test_unsupported_parameters_are_not_stored(self):
        if self.verba:
            entry = self.entry("fish-audio", options={"model": "transcribe-1-pro", "vocabulary": ["a"]})
        else:
            entry = self.entry("fish-audio", options={"model": "s3-pro-free", "speed": 1.2})
        self.assertEqual(self.save([entry]).status_code, 200)
        self.assertEqual(set(self.settings()["chain"][0]), {"stage", "enabled", "cloud_opt_in", "model"})

    def test_a_dropped_write_is_reported(self):
        with mock.patch("hermes_cli.config.save_config"):
            self.assertEqual(self.save([self.entry(self.local)]).status_code, 403)

    def test_stale_revision_is_refused(self):
        revision = self.state()["revision"]
        self.assertEqual(self.save([self.entry(self.local)]).status_code, 200)
        response = self.save([], revision=revision)
        self.assertEqual((response.status_code, response.json()["code"]), (409, "stale"))
        self.assertEqual(len(self.settings()["chain"]), 1)

    def test_cloud_needs_explicit_confirmation(self):
        chain = [self.entry(self.cloud, cloud_opt_in=True)]
        response = self.save(chain, {"local_only": False})
        self.assertEqual((response.status_code, response.json()["stages"]), (409, [self.cloud]))
        self.assertFalse((self.home / "config.yaml").exists())
        self.assertEqual(self.save(chain, {"local_only": False}, [self.cloud]).status_code, 200)
        # Already live: no second question. Kept local: no question at all.
        self.assertEqual(self.save([self.entry(self.cloud, 0, cloud_opt_in=True)], {"local_only": False}).status_code, 200)
        self.assertEqual(self.save([self.entry(self.cloud, 0, cloud_opt_in=True)], {"local_only": True}).status_code, 200)
        response = self.save([self.entry(self.cloud, 0, cloud_opt_in=True)], {"local_only": False})
        self.assertEqual(response.status_code, 409)

    def test_cleared_options_read_as_unset(self):
        key = "silence_threshold" if self.verba else "language"
        self.assertEqual(self.save([self.entry(self.local)], {"local_only": True, key: 50 if self.verba else "de",
                                                             "chain_timeout": 20}).status_code, 200)
        response = self.save([self.entry(self.local, 0)], {"local_only": True, key: None, "chain_timeout": None})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["globals"][key])
        self.assertIsNone(self.settings()[key])
        with mock.patch.dict(api.plugin.STAGES, {self.local: FakeStage(False)}):
            result = self.client.post("/test", json={"target": "chain", "language": "de",
                                                     "revision": response.json()["revision"]})
        self.assertEqual(result.json()["status"], "ok", result.text)

    def test_language(self):
        response = self.save([self.entry(self.local)], {"local_only": True, "language": "de"})
        self.assertEqual(response.status_code, 200, response.text)
        where = self.config()["stt"]["verba"] if self.verba else self.settings()
        self.assertEqual(where["language"], "de")
        self.assertEqual(self.save([], {"local_only": True, "language": "fr"}).status_code, 422)

    # -- own server ------------------------------------------------------------

    def own(self, url, index=None, **options):
        return self.entry("crispasr" if self.verba else "sonora", index, cloud_opt_in=True,
                          options=dict({"base_url": url}, **options))

    def test_own_server_address_and_consent(self):
        name = "crispasr" if self.verba else "sonora"
        for bad in ("http://8.8.8.8", "http://user:pw@10.0.0.1", "ftp://10.0.0.1", "speech.lan"):
            response = self.save([self.own(bad)])
            self.assertEqual(response.status_code, 422, f"{bad}: {response.text}")
        self.assertEqual(self.save([self.own("http://10.0.0.1", key_env="MISTRAL_API_KEY")]).status_code, 422)
        live = {"local_only": False}
        response = self.save([self.own("http://10.0.0.1:8000/v1", model="my-model")], live)
        self.assertEqual((response.status_code, response.json()["stages"]), (409, [name]))
        response = self.save([self.own("http://10.0.0.1:8000/v1", model="my-model")], live, [name])
        self.assertEqual(response.status_code, 200, response.text)
        saved = self.settings()["chain"][0]
        self.assertEqual((saved["base_url"], saved["model"]), ("http://10.0.0.1:8000", "my-model"))
        same = self.own("http://10.0.0.1:8000", 0, model="my-model")
        self.assertEqual(self.save([same], live).status_code, 200)
        # Another address is another recipient: ask again.
        response = self.save([self.own("http://10.0.0.2", 0)], live)
        self.assertEqual((response.status_code, response.json()["stages"]), (409, [name]))
        self.assertEqual(self.settings()["chain"][0]["base_url"], "http://10.0.0.1:8000")
        # Switched off, its catalog can still be fetched with the key: ask for a new address too.
        off = dict(self.own("http://10.0.0.1:8000", 0), enabled=False)
        self.assertEqual(self.save([off], live).status_code, 200)
        response = self.save([dict(self.own("http://10.0.0.3", 0), enabled=False)], live)
        self.assertEqual((response.status_code, response.json()["stages"]), (409, [name]))

    def test_own_server_catalog_and_test(self):
        name = "crispasr" if self.verba else "sonora"
        server = FakeServer(self)
        server.route("/v1/models", {"data": [{"id": "served-model"}]})
        server.route("/v1/voices", {"data": [{"id": "served-voice", "name": "S", "languages": ["de"]}]})
        server.route("/v1/audio/transcriptions", {"text": ""})
        server.route("/v1/audio/speech", wav())
        os.environ["CRISPASR_API_KEY" if self.verba else "SONORA_API_KEY"] = CANARY
        entry = {"stage": name, "enabled": True, "cloud_opt_in": True, "base_url": server.url,
                 "voice": "served-voice"}
        self.seed([entry])
        self.assertEqual(self.refresh(name).status_code, 409)  # local only
        self.assertEqual(server.requests, [])
        self.seed([entry], local_only=False)
        self.assertEqual(self.refresh(name).json(), {"error": ""})
        state = self.state()
        info = next(item for item in state["stages"] if item["name"] == name)
        self.assertTrue(info["self_hosted"])
        self.assertEqual([m["id"] for m in info["catalog"]["models"] if m["listed"]], ["served-model"])
        self.assertNotIn(CANARY, json.dumps(state))
        server.requests.clear()
        response = self.run_test(0)
        self.assertEqual((response.status_code, response.json()["stages"]), (409, [name]))
        self.assertEqual(server.requests, [])
        result = self.run_test(0, confirm_remote=[name]).json()
        self.assertEqual(result["status"], "silence" if self.verba else "ok", result)
        self.assertEqual(len(server.requests), 1)
        self.assertNotIn(CANARY, self.logs.getvalue())

    def test_a_password_in_a_hand_written_address_is_not_shown(self):
        self.seed([{"stage": "crispasr" if self.verba else "sonora", "base_url": f"https://u:{CANARY}@speech.lan"}])
        self.assertNotIn(CANARY, json.dumps(self.state()))

    # -- tests endpoint ------------------------------------------------------

    def run_test(self, target="chain", **body):
        body = dict({"target": target, "language": "de", "revision": self.state()["revision"]}, **body)
        return self.client.post("/test", json=body)

    def test_local_only_never_reaches_a_cloud_stage(self):
        self.seed([{"stage": self.cloud, "enabled": True, "cloud_opt_in": True}])
        stage = FakeStage(True)
        with mock.patch.dict(api.plugin.STAGES, {self.cloud: stage}):
            for target in ("chain", 0):
                result = self.run_test(target)
                self.assertEqual(result.json()["attempts"][0]["status"], "blocked_local_only", result.text)
        self.assertEqual(stage.calls, [])

    def test_remote_test_runs_only_what_was_confirmed(self):
        self.seed([{"stage": self.cloud, "enabled": False, "cloud_opt_in": True},
                   {"stage": self.other, "enabled": True, "cloud_opt_in": True},
                   {"stage": self.local, "enabled": True}], local_only=False)
        first, second, local = FakeStage(True), FakeStage(True), FakeStage(False)
        with mock.patch.dict(api.plugin.STAGES, {self.cloud: first, self.other: second, self.local: local}):
            response = self.run_test(0)
            self.assertEqual((response.status_code, response.json()["stages"]), (409, [self.cloud]))
            self.assertEqual(self.run_test("chain", confirm_remote=[self.cloud]).status_code, 409)
            self.assertEqual(first.calls + second.calls + local.calls, [])
            result = self.run_test(0, confirm_remote=[self.cloud]).json()
            self.assertEqual((result["status"], len(first.calls), len(second.calls)), ("ok", 1, 0))
            self.assertTrue(result["audio"])
            self.assertEqual(self.run_test(2).json()["attempts"][0]["stage"], self.local)
        self.assertNotIn("synthetic transcript", self.logs.getvalue())

    def test_stage_without_opt_in_is_not_called(self):
        self.seed([{"stage": self.cloud, "enabled": True, "cloud_opt_in": False}], local_only=False)
        stage = FakeStage(True)
        with mock.patch.dict(api.plugin.STAGES, {self.cloud: stage}):
            self.assertEqual(self.run_test(0).json()["attempts"][0]["status"], "needs_opt_in")
        self.assertEqual(stage.calls, [])

    def test_bad_test_requests(self):
        self.seed([{"stage": self.local, "enabled": True}])
        for body, status in (({"target": 3}, 422), ({"target": "x"}, 422), ({"language": "fr"}, 422),
                             ({"revision": "old"}, 409)):
            self.assertEqual(self.run_test(**body).status_code, status, body)

    # -- models ---------------------------------------------------------------

    def fake_store(self, root=None):
        family = next(iter(api.spec.FAMILIES))
        catalog = {}
        for variant in ("one", "two"):
            data = variant.encode() * 100
            catalog[f"{family}/{variant}"] = {
                "family": family, "variant": variant, "slot": family, "languages": ["de"], "license": "MIT",
                "license_url": "https://example.invalid/license", "revision": "r1",
                "base": "https://example.invalid/", "files": [
                    {"path": "model.bin", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}]}
        store = api.models.Store(root or self.home / f"{api.NAME}-models", catalog)
        for target, value in ((api.plugin, "store"), (api.plugin.engines, "missing")):
            patcher = mock.patch.object(target, value, (lambda: store) if value == "store" else (lambda _: []))
            patcher.start()
            self.addCleanup(patcher.stop)
        return store, family

    @staticmethod
    def fetch(store, url, target, spec, progress, cancel, retries, opener):
        variant = "one" if spec["sha256"] == hashlib.sha256(b"one" * 100).hexdigest() else "two"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(variant.encode() * 100)
        progress(spec["path"], spec["size"], spec["size"])

    def act(self, action, **body):
        response = self.client.post(f"/models/{action}", json=body)
        api._jobs.wait(str(api.plugin.store().root))
        return response

    def job(self):
        return self.client.get("/jobs").json()["jobs"][-1]

    def test_download_needs_the_license_and_a_known_model(self):
        store, family = self.fake_store()
        response = self.act("download", model=f"{family}/one")
        self.assertEqual((response.status_code, response.json()["code"]), (409, "license"))
        self.assertEqual(self.act("download", model="../../x", accept_license=True).status_code, 404)
        self.assertEqual(self.client.get("/jobs").json()["jobs"], [])

    def test_download_activate_failure_and_rollback(self):
        store, family = self.fake_store()
        ok = {"seconds_load": 0.5, "seconds_total": 1.5, "peak_rss_bytes": 123}
        with mock.patch.object(api.models.Store, "_fetch", self.fetch):
            for variant in ("one", "two"):
                self.assertEqual(self.act("download", model=f"{family}/{variant}", accept_license=True).status_code, 200)
                self.assertEqual((self.job()["state"], self.job()["done_bytes"]), ("done", 300))
        with mock.patch.object(api.models, "run_worker", return_value=ok):
            self.act("activate", model=f"{family}/one")
        with mock.patch.object(api.models, "run_worker", side_effect=api.models.ModelError("model check failed: x")):
            self.act("activate", model=f"{family}/two")
        self.assertEqual((self.job()["state"], self.job()["error"]), ("failed", "model check failed: x"))
        by_variant = lambda: {m["variant"]: m for m in self.state()["models"]}
        self.assertTrue(by_variant()["one"]["active"])
        self.assertEqual(by_variant()["one"]["ram_bytes"], 123)
        self.assertFalse(by_variant()["two"]["tested"])
        with mock.patch.object(api.models, "run_worker", return_value=ok):
            self.act("activate", model=f"{family}/two")
            self.assertTrue(by_variant()["one"]["previous"])
            self.act("rollback", slot=family)
        self.assertTrue(by_variant()["one"]["active"])
        self.assertEqual(self.act("rollback", slot="nope").status_code, 409)

    def test_one_job_at_a_time_cancel_and_retry(self):
        store, family = self.fake_store()
        started = threading.Event()

        def slow(store_, url, target, spec, progress, cancel, retries, opener):
            progress(spec["path"], 10, spec["size"])
            started.set()
            cancel.wait(10)
            raise api.models.Cancelled("download cancelled")

        with mock.patch.object(api.models.Store, "_fetch", slow):
            job = self.client.post("/models/download", json={"model": f"{family}/one", "accept_license": True}).json()
            self.assertTrue(started.wait(5))
            self.assertEqual((self.job()["state"], self.job()["done_bytes"], self.job()["total_bytes"]),
                             ("running", 10, 300))
            second = self.client.post("/models/download", json={"model": f"{family}/two", "accept_license": True})
            self.assertEqual(second.status_code, 409)
            self.assertEqual(self.client.post(f"/jobs/{job['id']}/cancel").status_code, 200)
            api._jobs.wait(str(store.root))
        self.assertEqual(self.job()["state"], "cancelled")
        with mock.patch.object(api.models.Store, "_fetch", self.fetch):
            self.act("download", model=f"{family}/one", accept_license=True)
        self.assertEqual(self.job()["state"], "done")
        self.assertEqual(len(self.client.get("/jobs").json()["jobs"]), 1)

    def test_unexpected_job_errors_show_the_type_only(self):
        store, family = self.fake_store()
        with mock.patch.object(api.models.Store, "_fetch", side_effect=RuntimeError(CANARY)):
            self.act("download", model=f"{family}/one", accept_license=True)
        self.assertEqual(self.job()["error"], "RuntimeError")
        self.assertNotIn(CANARY, self.logs.getvalue())

    # -- profiles ---------------------------------------------------------------

    def test_profiles_share_nothing(self):
        self.assertEqual(self.save([self.entry(self.local)]).status_code, 200)
        self.assertEqual(self.client.put(f"/keys/{self.key}", json={"value": CANARY}).status_code, 200)
        first = copy.deepcopy(self.config())
        other = self.home.parent / "b"
        other.mkdir()
        os.environ["HERMES_HOME"] = str(other)
        os.environ.pop(self.key, None)  # Hermes' profile scope does this for a running dashboard
        state = self.state()
        self.assertEqual(state["chain"], [])
        self.assertFalse(any(key["set"] for key in state["keys"]))
        self.assertEqual(state["jobs"], [])
        self.assertEqual(self.save([self.entry(self.cloud, enabled=False)]).status_code, 200)
        os.environ["HERMES_HOME"] = str(self.home)
        self.assertEqual(self.config(), first)

    def test_a_request_for_another_profile_changes_nothing(self):
        scope = self.state()["scope"]
        other = self.home.parent / "b"
        other.mkdir()
        os.environ["HERMES_HOME"] = str(other)
        self.assertNotEqual(self.state()["scope"], scope)
        stale = {"scope": scope}
        calls = [
            self.client.put("/settings", params=stale, json={
                "revision": self.state()["revision"], "chain": [self.entry(self.local)],
                "globals": {"local_only": True}}),
            self.client.put(f"/keys/{self.key}", params=stale, json={"value": CANARY}),
            self.client.delete(f"/keys/{self.key}", params=stale),
            self.client.post("/models/download", params=stale, json={}),
            self.client.post("/jobs/x/cancel", params=stale),
            self.client.post("/catalog/mistral", params=stale, json={}),
            self.client.post("/test", params=stale, json={}),
            self.client.get("/jobs", params=stale),
        ]
        for response in calls:
            self.assertEqual((response.status_code, response.json()["code"]), (409, "profile"), response.text)
        self.assertEqual(list(other.iterdir()), [])
        self.assertEqual(self.client.get("/jobs", params={"scope": self.state()["scope"]}).status_code, 200)


if __name__ == "__main__":
    unittest.main()
