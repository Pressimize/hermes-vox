"""Speech synthesis on the user's own Sonora server (the Sonora project, SPEC.md).

``GET /v1/models``, ``GET /v1/voices?model=`` and ``POST /v1/audio/speech`` with a PCM WAV answer,
converted locally to the requested format.
"""

from __future__ import annotations

import time
from typing import Any, Mapping, Optional

from . import audio, catalogs
from .cloud import json_body
from .cloud_tts import LANGUAGES, TTSStage, _spoken, _voice, deliver
from .decode import find_ffmpeg
from .routing import StageError
from .selfhosted import SelfHosted

MAX_CHARS = 4000  # Sonora's limit for one request
MAX_MODELS = 16  # asked for their voices one by one


class Sonora(SelfHosted, TTSStage):
    name = "sonora"
    key_name = "SONORA_API_KEY"
    key_pattern = r"SONORA_[A-Z0-9_]{1,40}"
    discovers = ("models", "voices")
    models = dict.fromkeys(("neutts-mini-1", "pokka-mini"))
    default_model = "neutts-mini-1"

    def is_available(self) -> bool:
        return bool(find_ffmpeg())

    def configured_voices(self, entry: Mapping[str, Any]) -> list[dict[str, Any]]:
        return super().configured_voices(entry) if self.configured(entry) else []

    def voices_of(self, record: Mapping[str, Any], catalog: Mapping[str, Any]) -> list[dict[str, Any]]:
        return super().voices_of(record, {"voices": [
            item for item in catalog["voices"] if record["id"] in item.get("models", [record["id"]])]})

    def discover(self, client, credential):
        url, key = credential.split("\n", 1)
        headers = {"Authorization": f"Bearer {key}"}
        models, voices = [], {}
        for item in catalogs.rows(client.json(url + "/v1/models", headers).get("data"))[:MAX_MODELS]:
            record = catalogs.model(item.get("id"), item.get("name"), item.get("languages"))
            if not record:
                continue
            models.append(record)
            reply = client.json(url + "/v1/voices", headers, {"model": record["id"]})
            for row in catalogs.rows(reply.get("data")):
                found = catalogs.voice(row.get("id"), row.get("name"), row.get("languages"), models=[])
                if found:
                    known = voices.setdefault(found["id"], found)
                    known["languages"] = sorted({*known["languages"], *found["languages"]})
                    known["models"].append(record["id"])
        return {"models": models, "voices": list(voices.values())}

    def _language(self, options: Mapping[str, Any], record: Mapping[str, Any]) -> str:
        """Sonora wants a language. Without one: the first language with a configured voice, else
        what the catalog says about the voice, else German."""
        voice = options.get("voice")
        if isinstance(voice, Mapping):
            return next((code for code in LANGUAGES if voice.get(code)), "de")
        known = next((item["languages"] for item in self.catalog(options)["voices"] if item["id"] == voice), [])
        return next((code for code in LANGUAGES if code in known and catalogs.speaks(record, code)), "de")

    def synthesize(self, text: str, output_path: str, *, language: Optional[str] = None, speed=None,
                   options=None, timeout=30.0, cancel=None) -> None:
        # ``speed`` is not sent: Sonora rejects values it does not support.
        options = options or {}
        deadline = time.monotonic() + timeout
        url, key = self.server(options), self.key(options)
        record = self.info(options.get("model"), language, options)
        language = language or self._language(options, record)
        voice = _voice(options, language, {})
        if not voice:
            raise StageError("no_voice")
        if not find_ffmpeg():
            raise StageError("no_ffmpeg")
        spoken = _spoken(text, language)
        if len(spoken) > MAX_CHARS:
            raise StageError("text_too_long")
        reply = self.post(url + "/v1/audio/speech", {"Authorization": f"Bearer {key}"}, json_body({
            "model": record["id"], "input": spoken, "voice": voice, "language": language,
            "response_format": "wav"}), timeout, cancel)
        if cancel is not None and cancel.is_set():
            raise StageError("timeout")
        if not audio.is_valid(reply, "wav"):
            raise StageError("bad_response")
        deliver(reply, output_path, deadline - time.monotonic(), source="wav")
