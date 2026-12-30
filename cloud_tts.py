"""Cloud speech synthesis: Edge (through a proxy), ElevenLabs, Mistral Voxtral, OpenRouter
and Fish Audio.

Every vendor is asked for MP3; a local ffmpeg converts it to the requested format. Without
ffmpeg nothing is sent, because the answer could not be checked. Endpoints, curated model IDs and
voices checked against the vendors' documentation and API descriptions on 2026-12-29.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import importlib.util
import math
import re
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Mapping, Optional

from . import catalogs
from .cloud import CloudStage, json_body, json_field, secret
from .decode import find_ffmpeg
from .german import filter_tags, units_to_german
from .routing import StageError

LANGUAGES = ("de", "en")
# suffix -> (codec, muxer)
_TARGETS = {"wav": ("pcm_s16le", "wav"), "ogg": ("libopus", "ogg"), "opus": ("libopus", "ogg"),
            "mp3": ("libmp3lame", "mp3"), "flac": ("flac", "flac")}
# what a server may answer with -> the only decoders allowed to read it
_SOURCES = {"mp3": "mp3,mp3float", "wav": "pcm_u8,pcm_s16le,pcm_s24le,pcm_s32le"}


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _speed(requested: Any, options: Mapping[str, Any], low: float, high: float) -> Optional[float]:
    """The request wins, then the stage's ``speed``; None leaves the vendor's default."""
    value = requested if _number(requested) else options.get("speed")
    return max(low, min(float(value), high)) if _number(value) else None


def _voice(options: Mapping[str, Any], language: Optional[str], defaults: Mapping[str, str]) -> str:
    """``voice``: one ID, or one per language ``{de: ..., en: ...}``. "" if none is known."""
    voice = options.get("voice") or defaults
    if isinstance(voice, Mapping):
        voice = next((voice[code] for code in ((language,) if language else LANGUAGES) if voice.get(code)), "")
    return voice if isinstance(voice, str) else ""


def _spoken(text: str, language: Optional[str]) -> str:
    if language == "de":
        text = units_to_german(text)
    text = filter_tags(text, ())  # expression tags are Supertonic's, each vendor has its own
    if not text.strip():
        raise StageError("no_text")
    return text


def deliver(data: bytes, output_path: str, timeout: float, source: str = "mp3") -> None:
    """Write the answer, in format *source*, in the format of *output_path*'s suffix."""
    if not data:
        raise StageError("bad_response")
    fmt = Path(output_path).suffix.lstrip(".").lower()
    if fmt == source:
        Path(output_path).write_bytes(data)
        return
    codec, muxer = _TARGETS[fmt]
    try:
        subprocess.run(
            [find_ffmpeg(), "-nostdin", "-hide_banner", "-v", "error", "-y",
             "-protocol_whitelist", "pipe,file", "-codec_whitelist", _SOURCES[source], "-f", source,
             "-i", "pipe:0", "-map", "0:a:0", "-c:a", codec, "-f", muxer, output_path],
            input=data, capture_output=True, check=True, timeout=max(1.0, timeout),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        raise StageError("bad_response") from None


class TTSStage(CloudStage):
    """Subclasses implement ``request(text, voice, model, language, speed, options, timeout, cancel) -> mp3``."""

    default_voices: Mapping[str, str] = {}
    voice_names: Mapping[str, str] = {}
    voice_optional = False

    def is_available(self) -> bool:
        return bool(find_ffmpeg()) and super().is_available()

    def voices_for(self, model: str) -> Mapping[str, str]:
        return self.default_voices

    def curated_voices(self) -> list:
        return [catalogs.voice(voice, self.voice_names.get(voice, voice), [code])
                for code, voice in self.default_voices.items()]

    def voices_of(self, record: Mapping[str, Any], catalog: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Catalog voices the model can use, one row per German or English voice."""
        return [{"id": item["id"], "name": item["name"], "language": code}
                for item in catalog["voices"] for code in LANGUAGES if catalogs.speaks(item, code)]

    def configured_voices(self, entry: Mapping[str, Any]) -> list[dict[str, Any]]:
        """This entry's voice per language, then those of the cached catalog. The vendor is not asked."""
        if not self.is_available():
            return []
        record = self.info(entry.get("model"), options=entry)
        found = []
        for language in LANGUAGES:
            voice = _voice(entry, language, self.voices_for(record["id"]))
            if voice:
                found.append({"id": voice, "name": voice, "language": language})
        catalog = self.catalog(entry)
        if catalog["fetched_at"] is not None:
            known = {(item["id"], item["language"]) for item in found}
            found += [item for item in self.voices_of(record, catalog)
                      if (item["id"], item["language"]) not in known]
        return found

    def check_voice(self, voice: str, record: Mapping[str, Any]) -> None:
        """Raise if the vendor's catalog says this model does not take the voice."""

    def synthesize(self, text: str, output_path: str, *, language=None, speed=None, options=None,
                   timeout=30.0, cancel=None) -> None:
        options = options or {}
        deadline = time.monotonic() + timeout
        record = self.info(options.get("model"), language, options)
        model = record["id"]
        voice = _voice(options, language, self.voices_for(model))
        if not voice and not self.voice_optional:
            raise StageError("no_voice")
        if voice:
            self.check_voice(voice, record)
        if not find_ffmpeg():
            raise StageError("no_ffmpeg")
        mp3 = self.request(_spoken(text, language), voice, model, language, speed, options, timeout, cancel)
        if cancel is not None and cancel.is_set():
            raise StageError("timeout")
        deliver(mp3, output_path, deadline - time.monotonic())


class Mistral(TTSStage):
    name = "mistral"
    key_name = "MISTRAL_API_KEY"
    discovers = ("models", "voices")
    models_url = "https://api.mistral.ai/v1/models"
    voices_url = "https://api.mistral.ai/v2/audio/voices"  # presets and the account's own
    voice_names = {"voice_481": "Heidi", "voice_447": "Margaret"}
    url = "https://api.mistral.ai/v1/audio/speech"
    models = dict.fromkeys(("voxtral-mini-tts-3-1", "voxtral-mini-tts-3-0"))
    default_model = "voxtral-mini-tts-3-1"
    default_voices = {"de": "voice_481", "en": "voice_447"}  # Heidi, Margaret

    def discover(self, client, credential):
        headers = {"Authorization": f"Bearer {credential}"}

        def page(cursor):
            reply = client.json(self.voices_url, headers, {"page_size": 100, "type": "all", "page_token": cursor})
            return catalogs.rows(reply.get("data")), reply.get("next_page_token")

        voices = []
        for item in client.pages(page):
            custom = item.get("type") == "custom"
            # Presets are addressed by their slug (``voice_481``), an account's own voices by ID.
            voice_id = item.get("id") if custom else item.get("slug") or item.get("id")
            voices.append(catalogs.voice(voice_id, item.get("name"), item.get("languages"), account=custom))
        return {"models": catalogs.mistral_models(client.json(self.models_url, headers), "audio_speech"),
                "voices": voices}

    def request(self, text, voice, model, language, speed, options, timeout, cancel) -> bytes:
        # No speed parameter: pace is set by tags in the text.
        body: dict[str, Any] = {"model": model, "input": text, "voice_id": voice, "response_format": "mp3"}
        if language:
            body["language"] = language
        if _number(options.get("expressiveness")):
            body["expressiveness"] = max(1.0, min(float(options["expressiveness"]), 4.0))
        reply = self.post(self.url, {"Authorization": f"Bearer {self.key()}"}, json_body(body), timeout, cancel)
        try:
            return base64.b64decode(json_field(reply, "audio_data"), validate=True)
        except (binascii.Error, ValueError):
            raise StageError("bad_response") from None


class OpenRouter(TTSStage):
    name = "openrouter"
    key_name = "OPENROUTER_API_KEY"
    discovers = ("models",)  # voices come with each model
    deprecated = {"elevenlabs/eleven-turbo-v2.5": "Ersatz: elevenlabs/eleven-flash-v2.5",
                  "elevenlabs/eleven-turbo-v2": "Ersatz: elevenlabs/eleven-flash-v2.5"}
    url = "https://openrouter.ai/api/v1/audio/speech"
    # model -> supported speed range, None if it has no speed control
    models = {
        "mistralai/voxtral-mini-tts-3-1": None,
        "mistralai/voxtral-mini-tts-3-0": None,
        "microsoft/mai-voice-2.1": (0.5, 2.0),
        "microsoft/mai-voice-2.1-flash": (0.5, 2.0),
        "elevenlabs/eleven-multilingual-v2": (0.7, 1.2),
        "elevenlabs/eleven-flash-v2.5": (0.7, 1.2),
        "fish-audio/s2.1-pro": (0.5, 2.0),
        "elevenlabs/eleven-turbo-v2.5": (0.7, 1.2),
    }
    default_model = "mistralai/voxtral-mini-tts-3-1"

    def voices_for(self, model):
        return Mistral.default_voices if model.startswith("mistralai/voxtral-mini-tts-3") else {}

    def describe(self, model_id):
        limits = self.models[model_id]
        return {"speed": list(limits) if limits else None}

    def curated_voices(self):
        return []

    def voices_of(self, record, catalog):
        return [{"id": voice, "name": voice, "language": code} for voice in record.get("voices") or []
                for code in LANGUAGES if voice_language(voice) in ("", code)]

    def check_voice(self, voice, record):
        allowed = record.get("voices")  # an enum in the vendor's own description of the model
        if allowed and voice not in allowed:
            raise StageError("unsupported_voice")

    def discover(self, client, credential):
        return {"models": openrouter_tts_models(client)}

    def request(self, text, voice, model, language, speed, options, timeout, cancel) -> bytes:
        body: dict[str, Any] = {"model": model, "input": text, "voice": voice, "response_format": "mp3"}
        limits = self.info(model, options=options).get("speed")
        if limits:
            value = _speed(speed, options, *limits)
            if value is not None:
                body["speed"] = value
        return self.post(self.url, {"Authorization": f"Bearer {self.key()}"}, json_body(body), timeout, cancel)


class FishAudio(TTSStage):
    name = "fish-audio"
    key_name = "FISH_API_KEY"
    discovers = ("voices",)  # Fish has no list of its TTS engines
    voices_url = "https://api.fish.audio/model"
    url = "https://api.fish.audio/v1/tts"
    # ``s1`` retires on 2026-12-31 and is left out.
    models = dict.fromkeys(("s3-pro", "s3-pro-free", "s2.1-pro", "s2-pro", "drama-3"))
    default_model = "s3-pro"
    voice_optional = True  # without ``reference_id`` Fish uses its own default voice

    def discover(self, client, credential):
        headers = {"Authorization": f"Bearer {credential}"}

        def mine(number):
            number = number or 1
            reply = client.json(self.voices_url, headers, {"self": "true", "page_size": 100, "page_number": number})
            items = catalogs.rows(reply.get("items"))
            more = reply.get("has_more")
            if more is None:  # older replies report only the total
                more = len(items) == 100
            return items, number + 1 if more else None

        def record(item, account):
            if item.get("type") != "tts" or item.get("state") != "trained":
                return None
            return catalogs.voice(item.get("_id"), item.get("title"), item.get("languages"), account=account)

        own = [record(item, True) for item in client.pages(mine)]
        # The public library is huge: one page of the best-ranked voices per language, then the account's.
        public = []
        for code in LANGUAGES:
            reply = client.json(self.voices_url, headers, {"language": code, "page_size": 100, "page_number": 1})
            public += [record(item, False) for item in catalogs.rows(reply.get("items"))]
        return {"voices": public + own}

    def request(self, text, voice, model, language, speed, options, timeout, cancel) -> bytes:
        body: dict[str, Any] = {"text": text, "format": "mp3"}
        if voice:
            body["reference_id"] = voice
        if language:
            body["language"] = language  # number and date normalization only
        value = _speed(speed, options, 0.5, 2.0)
        if value is not None and model != "s3-pro-free":  # the free tier rejects it
            body["prosody"] = {"speed": value}
        # The model is a header; an unknown one is silently billed as ``s3-pro``.
        headers = {"Authorization": f"Bearer {self.key()}", "model": model}
        return self.post(self.url, headers, json_body(body), timeout, cancel)


class ElevenLabs(TTSStage):
    name = "elevenlabs"
    key_name = "ELEVENLABS_API_KEY"
    discovers = ("models", "voices")
    models_url = "https://api.elevenlabs.io/v1/models"
    voices_url = "https://api.elevenlabs.io/v2/voices"  # premade, saved and own voices of the account
    deprecated = {"eleven_turbo_v2_5": "Ersatz: eleven_flash_v2_5", "eleven_turbo_v2": "Ersatz: eleven_flash_v2",
                  "eleven_multilingual_v1": "Ersatz: eleven_multilingual_v2",
                  "eleven_monolingual_v1": "Ersatz: eleven_multilingual_v2"}
    url = "https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=mp3_44100_128"
    # ``eleven_flash_v2`` speaks English only and is left out.
    models = dict.fromkeys(
        ("eleven_multilingual_v2", "eleven_flash_v2_5", "eleven_v3", "eleven_v4", "eleven_v4_turbo",
         "eleven_turbo_v2_5"))
    default_model = "eleven_multilingual_v2"

    def discover(self, client, credential):
        headers = {"xi-api-key": credential}
        models = []
        for item in catalogs.rows(client.json(self.models_url, headers)):
            if item.get("can_do_text_to_speech") is not True:
                continue
            codes = [lang.get("language_id") for lang in item.get("languages") or [] if isinstance(lang, dict)]
            models.append(catalogs.model(item.get("model_id"), item.get("name"), codes))

        def page(cursor):
            reply = client.json(self.voices_url, headers, {
                "page_size": 100, "include_total_count": "false", "next_page_token": cursor})
            more = reply.get("has_more") is True
            return catalogs.rows(reply.get("voices")), reply.get("next_page_token") if more else None

        voices = []
        for item in client.pages(page):
            codes = [lang.get("language") for lang in item.get("verified_languages") or [] if isinstance(lang, dict)]
            if isinstance(item.get("labels"), dict):
                codes.append(item["labels"].get("language"))
            voices.append(catalogs.voice(item.get("voice_id"), item.get("name"), codes,
                                         account=item.get("category") != "premade",
                                         deprecated=item.get("is_legacy") is True))
        return {"models": models, "voices": voices}

    def request(self, text, voice, model, language, speed, options, timeout, cancel) -> bytes:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", voice):
            raise StageError("invalid_config")
        body: dict[str, Any] = {"text": text, "model_id": model}
        if language and not model.startswith(("eleven_multilingual", "eleven_monolingual")):  # they do not take it
            body["language_code"] = language
        settings: dict[str, Any] = {}
        for option, field in (("stability", "stability"), ("similarity", "similarity_boost")):
            if _number(options.get(option)):
                settings[field] = max(0.0, min(float(options[option]), 1.0))
        value = _speed(speed, options, 0.7, 1.2)
        if value is not None:
            settings["speed"] = value
        if settings:
            body["voice_settings"] = settings
        url = self.url.format(voice=urllib.parse.quote(voice, safe=""))
        return self.post(url, {"xi-api-key": self.key()}, json_body(body), timeout, cancel)


class Edge(TTSStage):
    """Microsoft Edge's online voices through the ``edge-tts`` package. No key; it never connects
    without an explicit HTTP proxy."""

    name = "edge"
    discovers = ("voices",)
    models = {"edge": None}
    default_model = "edge"
    default_voices = {"de": "de-DE-KatjaNeural", "en": "en-US-AriaNeural"}

    def credential(self, options=None):
        """The proxy: without one nothing connects, discovery included."""
        proxy = secret("EDGE_TTS_PROXY") or (options or {}).get("proxy")
        if isinstance(proxy, str) and urllib.parse.urlsplit(proxy).scheme in ("http", "https"):
            return proxy
        return ""

    def discover(self, client, credential):
        if importlib.util.find_spec("edge_tts") is None:
            raise StageError("unavailable")
        import edge_tts

        async def listing():
            return await asyncio.wait_for(edge_tts.list_voices(proxy=credential), catalogs.TIMEOUT)

        try:
            found = asyncio.run(listing())
        except (asyncio.TimeoutError, TimeoutError):
            raise StageError("timeout") from None
        except Exception:  # aiohttp messages can contain the proxy URL
            raise StageError("network") from None
        voices = []
        for item in catalogs.rows(found)[:catalogs.MAX_ITEMS]:
            voice_id, locale = item.get("ShortName"), item.get("Locale")
            # A stage voice has to fit its language, so only German and English locales are offered.
            if catalogs.language(locale) in LANGUAGES:
                voices.append(catalogs.voice(voice_id, voice_id, [locale],
                                             deprecated=item.get("Status") == "Deprecated"))
        return {"voices": voices}

    def is_available(self) -> bool:
        return bool(find_ffmpeg()) and importlib.util.find_spec("edge_tts") is not None

    def request(self, text, voice, model, language, speed, options, timeout, cancel) -> bytes:
        # The secret wins: a proxy URL with a password does not belong into config.yaml.
        proxy = self.credential(options)
        if not proxy:
            raise StageError("no_proxy")
        kwargs: dict[str, Any] = {"proxy": proxy, "connect_timeout": max(1, int(min(timeout, 10))),
                                  "receive_timeout": max(1, int(timeout))}
        value = _speed(speed, options, 0.5, 2.0)
        if value is not None:
            kwargs["rate"] = f"{round((value - 1) * 100):+d}%"
        for option, pattern in (("volume", r"[+-]\d+%"), ("pitch", r"[+-]\d+Hz")):
            if option in options:
                if not isinstance(options[option], str) or not re.fullmatch(pattern, options[option]):
                    raise StageError("invalid_config")
                kwargs[option] = options[option]
        try:
            return asyncio.run(asyncio.wait_for(self._stream(text, voice, kwargs, cancel), timeout))
        except StageError:
            raise
        except (asyncio.TimeoutError, TimeoutError):
            raise StageError("timeout") from None
        except Exception:  # aiohttp and edge-tts messages can contain the proxy URL
            raise StageError("network") from None

    async def _stream(self, text: str, voice: str, kwargs: Mapping[str, Any],
                      cancel: Optional[threading.Event]) -> bytes:
        import edge_tts

        audio = bytearray()
        async for chunk in edge_tts.Communicate(text, voice, **kwargs).stream():
            if cancel is not None and cancel.is_set():
                raise StageError("timeout")
            if chunk["type"] == "audio":
                audio += chunk["data"]
        return bytes(audio)


def voice_language(voice: str) -> str:
    """The language an OpenRouter voice ID names (``de-DE-…``, ``en_…``, ``…-en``), else ""."""
    found = re.match(r"([a-z]{2})-[A-Z]{2}-|(de|en)_|.*-(de|en|fr|es|it|ja|nl|pt|zh|ko)$", voice)
    return next((group for group in found.groups() if group), "") if found else ""


def openrouter_tts_models(client) -> list:
    """Both public lists, so no key is sent: expiry and voices from the model list, languages and
    speed from the speech list."""
    listing = client.json("https://openrouter.ai/api/v1/models", params={"output_modalities": "speech"})
    details = client.json("https://openrouter.ai/api/v1/audio/speech/models")
    extra = {}
    for item in catalogs.rows(details.get("data")):
        for output in item.get("output_modalities") or []:
            if isinstance(output, dict) and output.get("type") == "speech":
                extra[item.get("id")] = output
    out = []
    for item in catalogs.rows(listing.get("data")):
        output = extra.get(item.get("id"), {})
        supported = output.get("supported_parameters") or {}
        formats = (supported.get("response_format") or {}).get("values")
        if formats and "mp3" not in formats:  # the plugin asks every vendor for MP3
            continue
        speed = supported.get("speed") or {}
        limits = [speed.get("min"), speed.get("max")]
        voices = [voice for voice in item.get("supported_voices") or []
                  if catalogs.valid_id(voice) and voice_language(voice) in ("", *LANGUAGES)]
        record = catalogs.model(item.get("id"), item.get("name"), output.get("languages"),
                                speed=limits if all(map(_number, limits)) else None,
                                voices=voices[:catalogs.MAX_VOICES_PER_MODEL])
        expires = catalogs.text(item.get("expiration_date"), 10)
        if record and expires:
            record.update(deprecated=True, note=f"wird am {expires} abgeschaltet")
        out.append(record)
    return out


STAGES = {"edge": Edge, "elevenlabs": ElevenLabs, "mistral": Mistral, "openrouter": OpenRouter,
          "fish-audio": FishAudio}
