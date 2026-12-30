"""Router stages over the installed local models."""

from __future__ import annotations

import threading
from typing import Any, Callable, Mapping, Optional

from . import engines
from .models import ModelError, Store

LANGUAGES = ("de", "en")


def slot_of(family: str, language: str) -> str:
    """Supertonic speaks both languages; Piper has one active voice per language."""
    return f"piper:{language}" if family == "piper" else family


class LocalStage:
    remote = False

    def __init__(self, family: str, store: Callable[[], Store]):
        self.family, self._store = family, store
        self._lock = threading.Lock()
        self._loaded: dict[str, tuple] = {}  # slot -> (key, engine)

    def _ready(self, store: Store) -> list[str]:
        return [model_id for model_id, meta in store.catalog.items()
                if meta["family"] == self.family and store.usable(model_id)]

    def is_available(self) -> bool:
        return not engines.missing(self.family) and bool(self._ready(self._store()))

    def list_voices(self) -> list[dict[str, Any]]:
        """Voices of the models that would run now, read from disk without loading a model."""
        if engines.missing(self.family):
            return []
        store, voices = self._store(), []
        for language in LANGUAGES:
            try:
                model_id = store.resolve(slot_of(self.family, language))
            except ModelError:
                continue
            if self.family == "piper":
                names = [store.meta(model_id)["variant"]]
            else:
                names = sorted(p.stem for p in (store.path(model_id) / "voice_styles").glob("*.json"))
            voices += [{"id": name, "name": name, "language": language} for name in names]
        return voices

    def _engine(self, store: Store, model_id: str, options: Mapping[str, Any]):
        slot = store.meta(model_id)["slot"]
        load = engines.load_options(self.family, options)
        key = (str(store.path(model_id)), store.meta(model_id)["revision"], load)
        if self._loaded.get(slot, (None,))[0] != key:
            self._loaded.pop(slot, None)  # release the old model before loading the next one
            if not store.verify(model_id):
                raise ModelError("model files are damaged")
            self._loaded[slot] = (key, engines.ENGINES[self.family](store.path(model_id), *load))
        return self._loaded[slot][1]

    def _resolve(self, store: Store, language: Optional[str], variant: Optional[str]) -> tuple[str, Optional[str]]:
        """(model, language). Without a language, Piper takes its German voice before its English one."""
        if self.family != "piper":
            return store.resolve(self.family, variant), language
        failure = None
        for code in (language,) if language else LANGUAGES:
            try:
                return store.resolve(f"piper:{code}", variant), code
            except ModelError as error:
                failure = error
        raise failure

    def synthesize(self, text: str, output_path: str, *, language=None, speed=None, options=None,
                   timeout=30.0, cancel=None) -> None:
        options = options or {}
        store = self._store()
        model_id, language = self._resolve(store, language, options.get("model"))
        if not self._lock.acquire(timeout=timeout):
            raise TimeoutError("engine busy")
        try:
            samples, rate = self._engine(store, model_id, options).synthesize(
                text, language=language, speed=speed, options=options, timeout=timeout, cancel=cancel)
        finally:
            self._lock.release()
        engines.write_audio(output_path, samples, rate, timeout)
