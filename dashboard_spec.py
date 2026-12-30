"""What the dashboard page shows and accepts for Vox. ``dashboard/plugin_api.py`` reads this."""

from __future__ import annotations

import base64
import importlib.util
from typing import Any, Mapping

from . import STAGES as ADAPTERS
from . import cloud_tts, engines, sonora
from .cloud import secret
from .decode import find_ffmpeg
from .german import TAGS
from .models import ModelError, load_catalog
from .provider import VoxProvider
from .stages import slot_of

TITLE = "Vox – Sprachausgabe"
INTRO = "Spricht Text. Die Stufen werden von oben nach unten versucht, bis eine Audio liefert."
TEST_NOTE = "Der Test spricht einen festen Beispielsatz. Es werden keine eigenen Texte verwendet."
SECTION = "tts"
KEYS = [
    {"name": "SONORA_API_KEY", "label": "Sonora (eigener Server)"},
    {"name": "ELEVENLABS_API_KEY", "label": "ElevenLabs"},
    {"name": "MISTRAL_API_KEY", "label": "Mistral"},
    {"name": "OPENROUTER_API_KEY", "label": "OpenRouter"},
    {"name": "FISH_API_KEY", "label": "Fish Audio"},
    {"name": "EDGE_TTS_PROXY", "label": "Edge: HTTP(S)-Proxy-Adresse"},
]
FAMILIES = {"supertonic": "Supertonic (Deutsch und Englisch)", "piper": "Piper (eine Stimme je Modell und Sprache)"}

GLOBAL_FIELDS = [
    {"key": "local_only", "label": "Nur lokal", "type": "bool"},
    {"key": "language", "label": "Sprache", "type": "select",
     "options": [{"value": "", "label": "Nicht festgelegt"}, {"value": "de", "label": "Deutsch"},
                 {"value": "en", "label": "Englisch"}],
     "help": "Mit Deutsch werden Einheiten und Zahlen deutsch vorbereitet."},
    {"key": "chain_timeout", "label": "Zeitlimit der ganzen Kette (s)", "type": "number", "min": 1, "max": 600,
     "placeholder": "60"},
]

SUPERTONIC_VOICES = [f"{sex}{n}" for sex in "FM" for n in range(1, 6)]
_THREADS = {"key": "cpu_threads", "label": "CPU-Threads", "type": "int", "min": 1, "max": 64, "placeholder": "4"}


def _variants(family: str) -> list[str]:
    """The offline model catalog's variants of a local family."""
    return [meta["variant"] for meta in load_catalog().values() if meta["family"] == family]


def _options(values) -> list[dict[str, str]]:
    return [{"value": value, "label": value} for value in values]


def _speed(low: float, high: float, placeholder: str = "Standard", **extra: Any) -> dict[str, Any]:
    return {"key": "speed", "label": "Tempo", "type": extra.pop("type", "number"), "min": low, "max": high,
            "step": 0.05, "placeholder": placeholder, **extra}


_MODEL = {"key": "model", "label": "Modell", "type": "model"}  # options come from the stage's catalog


def _voice_field(label: str, pattern: str, defaults_by_model: Mapping[str, Mapping[str, str]], **extra: Any) -> dict:
    """``defaults``: model -> language -> voice ID used when the field is empty."""
    return {"key": "voice", "label": label, "type": "voice", "pattern": pattern, "max_length": 100,
            "defaults": {model: dict(voices) for model, voices in defaults_by_model.items()}, **extra}


def _cloud(stage: str, label: str, fields: list, key_name: str = "") -> dict[str, Any]:
    cls = cloud_tts.STAGES[stage]
    return {"label": label, "key_name": key_name or cls.key_name, "default_model": cls.default_model,
            "sends": f"den zu sprechenden Text (und Stimme, Tempo) an {label}", "fields": fields}


def _defaults(stage: str) -> dict[str, Mapping[str, str]]:
    adapter = cloud_tts.STAGES[stage]()
    return {model: adapter.voices_for(model) for model in adapter.models}


_ANY_ID = r"[A-Za-z0-9_.:-]+"

STAGES: dict[str, dict[str, Any]] = {
    "supertonic": {"label": "Supertonic (CPU)", "fields": [
        {"key": "voice", "label": "Stimme", "type": "select",
         "options": [{"value": "", "label": "Standard (F1)"}] + _options(SUPERTONIC_VOICES)},
        {"key": "blend", "label": "Stimmen mischen (Gewichte, ersetzt die Stimme)", "type": "blend",
         "options": _options(SUPERTONIC_VOICES)},
        _speed(*engines.SPEED_RANGE, "1.05", type="speed"),
        {"key": "steps", "label": "Syntheseschritte", "type": "int", "min": 1, "max": 100, "placeholder": "8"},
        {"key": "tags", "label": "Ausdrucks-Tags zulassen (leer = Standard)", "type": "multi", "options": _options(TAGS)},
        {"key": "sentences_per_tag", "label": "Sätze je Tag", "type": "int", "min": 1, "max": 100, "placeholder": "2"},
        {"key": "numbers", "label": "Deutsche Zahlen ausschreiben", "type": "bool", "default": True},
        _THREADS]},
    "piper": {"label": "Piper (CPU)", "fields": [
        {"key": "model", "label": "Stimme (Modell)", "type": "select",
         "options": [{"value": "", "label": "Aktives Modell je Sprache"}] + _options(_variants("piper"))},
        _speed(*engines.SPEED_RANGE, "1.0", type="speed"), _THREADS]},
    "sonora": {"label": "Sonora (eigener Server)", "key_name": sonora.Sonora.key_name, "self_hosted": True,
               "default_model": sonora.Sonora.default_model,
               "sends": "den zu sprechenden Text (und Stimme, Sprache) an deinen Sonora-Server", "fields": [
        {"key": "base_url", "label": "Server-Adresse", "type": "url", "required": True,
         "help": "Zum Beispiel https://sonora.example.org. http nur für private Adressen."},
        {"key": "model", "label": "Modell", "type": "model", "manual": True},
        _voice_field("Stimmen-ID", _ANY_ID, {}, required=True),
        {"key": "key_env", "label": "Name des Schlüssels in .env (leer = SONORA_API_KEY)", "type": "text",
         "pattern": sonora.Sonora.key_pattern}]},
    "edge": _cloud("edge", "Microsoft Edge (über Proxy)", [
        _voice_field("Stimme", r"(de|en)-[A-Z]{2}-[A-Za-z]+Neural", _defaults("edge"), locale=True),
        _speed(0.5, 2.0),
        {"key": "volume", "label": "Lautstärke (z. B. +10%)", "type": "text", "pattern": r"[+-]\d+%"},
        {"key": "pitch", "label": "Tonhöhe (z. B. -5Hz)", "type": "text", "pattern": r"[+-]\d+Hz"}],
        key_name="EDGE_TTS_PROXY"),
    "elevenlabs": _cloud("elevenlabs", "ElevenLabs", [
        _MODEL,
        _voice_field("Stimmen-ID", r"[A-Za-z0-9_-]+", _defaults("elevenlabs"), required=True),
        _speed(0.7, 1.2),
        {"key": "stability", "label": "Stabilität", "type": "number", "min": 0, "max": 1, "step": 0.05},
        {"key": "similarity", "label": "Ähnlichkeit", "type": "number", "min": 0, "max": 1, "step": 0.05}]),
    "mistral": _cloud("mistral", "Mistral", [
        _MODEL, _voice_field("Stimmen-ID", _ANY_ID, _defaults("mistral")),
        {"key": "expressiveness", "label": "Ausdrucksstärke", "type": "number", "min": 1, "max": 4, "step": 0.1}]),
    "openrouter": _cloud("openrouter", "OpenRouter", [
        _MODEL, _voice_field("Stimmen-ID", r"[A-Za-z0-9_.:-]+", _defaults("openrouter"),
                                                 required=True),
        _speed(0.5, 2.0, needs="speed")]),
    "fish-audio": _cloud("fish-audio", "Fish Audio", [
        _MODEL, _voice_field("Stimmen-ID", _ANY_ID, _defaults("fish-audio")),
        _speed(0.5, 2.0, models=[m for m in cloud_tts.FishAudio.models if m != "s3-pro-free"])]),
}


def missing(stage: str) -> list[str]:
    """What keeps *stage* from running, without contacting anyone."""
    if ADAPTERS[stage].remote:
        out = [] if find_ffmpeg() else ["ffmpeg"]
        if stage == "edge":
            if importlib.util.find_spec("edge_tts") is None:
                out.append("Python-Paket edge-tts")
            # A proxy in config.yaml counts too; the page adds that from the entry.
            if not secret("EDGE_TTS_PROXY"):
                out.append("Proxy (EDGE_TTS_PROXY)")
        elif not secret(ADAPTERS[stage].key_name):
            out.append(f"Schlüssel {ADAPTERS[stage].key_name}")
        return out
    out = [f"Python-Paket {package}" for package in engines.missing(stage)]
    store = ADAPTERS[stage]._store()
    for language in ("de", "en"):
        try:
            store.resolve(slot_of(stage, language))
            break
        except ModelError:
            continue
    else:
        out.append("aktiviertes Modell")
    return out


def run_test(settings: Mapping[str, Any], language: str) -> dict[str, Any]:
    language = language or settings.get("language") or "de"
    provider = VoxProvider(lambda: settings, ADAPTERS, cancelled=lambda: False)
    outcome = provider.render(settings, engines.SENTENCES[language], "wav", language=language)
    result = {"status": outcome.status, "attempts": outcome.attempts, "transcript": "",
              "text": engines.SENTENCES[language], "audio": "", "mime": "audio/wav", "audio_label": "Hörprobe"}
    if outcome.status == "ok":
        result["audio"] = base64.b64encode(outcome.value).decode("ascii")
    return result
