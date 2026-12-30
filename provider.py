"""Vox: the Hermes TTS provider over the stage router.

Stage contract: ``remote``, ``is_available()``, optional ``list_voices()`` or
``configured_voices(entry)`` (both offline) and
``synthesize(text, output_path, *, language, speed, options, timeout, cancel)``, which writes
audio matching the suffix of ``output_path``. ``options`` is the stage's own chain entry
(voice, model, blend, ...). ``language`` is "de", "en" or None.
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from agent.tts_provider import TTSProvider

from . import audio
from .decode import DEFAULT_TIMEOUT
from .routing import Outcome, Router, gate, interrupted

logger = logging.getLogger(__name__)


def normalize_language(language: Optional[str]) -> Optional[str]:
    code = (language or "").strip().lower().replace("_", "-").split("-")[0]
    if code in ("", "auto"):
        return None
    if code in ("de", "en"):
        return code
    raise ValueError("Vox supports German and English only")


def _locale(language: Any) -> str:
    return str(language or "").lower().replace("_", "-").split("-")[0]


class VoxProvider(TTSProvider):
    def __init__(
        self,
        settings: Callable[[], Mapping[str, Any]],
        stages: Mapping[str, Any],
        *,
        cancelled: Callable[[], bool] = interrupted,
    ):
        self._settings = settings
        self._router = Router(stages)
        self._cancelled = cancelled

    @property
    def name(self) -> str:
        return "vox"

    @property
    def voice_compatible(self) -> bool:
        return True  # Hermes converts non-Ogg output to Opus for voice messages.

    def is_available(self) -> bool:
        try:
            return self._router.available(self._settings())
        except Exception:
            return False

    def list_voices(self, language: Optional[str] = None) -> list[dict[str, Any]]:
        """Voices of the stages that may currently run; blocked stages are never asked."""
        wanted = normalize_language(language)
        settings = self._settings()
        local_only = settings.get("local_only", True) is not False
        allowed = {wanted} if wanted else {"de", "en", ""}
        voices: list[dict[str, Any]] = []
        chain = settings.get("chain")
        for entry in chain if isinstance(chain, list) else []:
            if gate(entry, self._router.stages, local_only):
                continue
            try:
                stage = self._router.stages[entry["stage"]]
                if hasattr(stage, "configured_voices"):  # cloud: depends on the entry
                    found = stage.configured_voices(entry)
                else:
                    found = getattr(stage, "list_voices", list)()
                voices += [v for v in found if _locale(v.get("language")) in allowed]
            except Exception:
                continue
        return voices

    def default_voice(self) -> Optional[str]:
        return None  # Voice IDs differ per vendor; each chain entry sets its own.

    def render(
        self, settings: Mapping[str, Any], text: str, fmt: str, *,
        language: Optional[str] = None, speed: Optional[float] = None,
    ) -> Outcome:
        """Run the chain; ``value`` of an ``ok`` outcome is the validated audio in *fmt*."""
        def call(stage, entry, timeout, cancel) -> bytes:
            # A private directory: a stage that outlives its timeout cannot touch the target.
            workdir = tempfile.mkdtemp(prefix="vox-")
            try:
                part = os.path.join(workdir, f"audio.{fmt}")
                stage.synthesize(
                    text, part, language=language, speed=speed, options=dict(entry),
                    timeout=timeout, cancel=cancel)
                data = Path(part).read_bytes()
                if not audio.is_valid(data, fmt, min(timeout, DEFAULT_TIMEOUT)):
                    raise ValueError("invalid audio")
                return data
            finally:
                shutil.rmtree(workdir, ignore_errors=True)

        return self._router.run(settings, call, cancelled=self._cancelled)

    def synthesize(
        self, text: str, output_path: str, *, voice: Optional[str] = None, model: Optional[str] = None,
        speed: Optional[float] = None, format: str = "mp3", **extra: Any,
    ) -> str:
        # ``voice`` / ``model`` are ignored on purpose: IDs differ per vendor.
        if not text.strip():
            raise ValueError("Vox got no text")
        settings = self._settings()
        language = normalize_language(extra.get("language") or settings.get("language"))
        target = Path(output_path)
        fmt = target.suffix.lstrip(".").lower()
        if fmt not in audio.FORMATS:
            fmt = format if format in audio.FORMATS else "mp3"
            target = target.with_suffix(f".{fmt}")
        outcome = self.render(settings, text, fmt, language=language, speed=speed)
        logger.info("vox %s: %s", outcome.status,
                    ", ".join(f"{a['stage']}={a['status']} {a['latency_ms']}ms" for a in outcome.attempts))
        if outcome.status != "ok":
            raise RuntimeError(f"Vox {outcome.status}: {outcome.summary()}")
        _write_atomic(target, outcome.value)
        return str(target)


def _write_atomic(target: Path, data: bytes) -> None:
    handle, part = tempfile.mkstemp(prefix=".vox-", dir=target.parent)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        os.replace(part, target)
    finally:
        if os.path.exists(part):
            os.unlink(part)
