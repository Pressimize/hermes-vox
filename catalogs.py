"""Model and voice catalogs of the cloud stages: curated entries plus what the vendor reports.

Only ``refresh`` uses the network, and the dashboard calls it only for a stage the profile has opted
in. Everything else reads the profile's cache file, so validating and speaking stay offline. A cache
file belongs to one key (or proxy): after a change it is ignored. Vendor text is untrusted and is
reduced to short, checked fields.

``catalogs.py`` is identical in hermes-verba and hermes-vox.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from .routing import StageError

LANGUAGES = ("de", "en")
TTL = 24 * 3600
TIMEOUT = 25.0  # for a whole refresh, every page included
MAX_PAGES = 20
MAX_ITEMS = 2000
MAX_BYTES = 8 * 1024 * 1024  # one reply, and one cache file
MAX_VOICES_PER_MODEL = 1000
_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:/-]{0,127}")
_CODES = {"de": "de", "deu": "de", "ger": "de", "german": "de", "en": "en", "eng": "en", "english": "en"}

logger = logging.getLogger(__name__)


# -- records ---------------------------------------------------------------

def valid_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_ID.fullmatch(value))


def language(code: Any) -> str:
    """``de-DE`` and ``deu`` are ``de``; other languages keep their primary subtag."""
    if not isinstance(code, str):
        return ""
    head = code.strip().lower().replace("_", "-").split("-")[0]
    head = _CODES.get(head, head)
    return head if 0 < len(head) <= 12 and head.isalpha() else ""


def languages(codes: Any) -> list[str]:
    if not isinstance(codes, (list, tuple)):
        return []
    return sorted({language(code) for code in codes} - {""})


def speaks(record: Mapping[str, Any], wanted: str = "") -> bool:
    """A record without language information is not ruled out."""
    known = record.get("languages") or []
    return not known or (wanted in known if wanted else any(code in known for code in LANGUAGES))


def text(value: Any, limit: int = 120) -> str:
    return "".join(c for c in value if c.isprintable())[:limit].strip() if isinstance(value, str) else ""


def model(model_id: Any, name: Any = "", codes: Any = (), **extra: Any) -> Optional[dict]:
    """A model record, or None if the ID is not one we would send back to a vendor."""
    if not valid_id(model_id):
        return None
    return {"id": model_id, "name": text(name) or model_id, "languages": languages(codes), **extra}


def voice(voice_id: Any, name: Any = "", codes: Any = (), **extra: Any) -> Optional[dict]:
    return model(voice_id, name, codes, **extra)


def rows(value: Any) -> list:
    """The dicts of a list a vendor sent."""
    if not isinstance(value, list):
        raise StageError("bad_response")
    return [item for item in value if isinstance(item, dict)]


# -- fetching --------------------------------------------------------------

class Client:
    """Bounded GETs against the fixed URLs the adapters name. ``get`` sends one request."""

    def __init__(self, get: Callable[[str, Mapping[str, str], float, int], bytes], timeout: float = TIMEOUT):
        self._get, self._deadline = get, time.monotonic() + timeout
        self.truncated = False

    def json(self, url: str, headers: Optional[Mapping[str, str]] = None,
             params: Optional[Mapping[str, Any]] = None) -> Any:
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise StageError("timeout")
        try:
            return json.loads(self._get(url, headers or {}, left, MAX_BYTES).decode("utf-8"))
        except (ValueError, RecursionError):
            raise StageError("bad_response") from None

    def pages(self, fetch: Callable[[Any], tuple[list, Any]]) -> list:
        """``fetch(cursor) -> (items, next cursor or None)``, starting with None. Stops at the
        page and item limits and on a repeated cursor."""
        items: list = []
        cursor, seen = None, set()
        for _ in range(MAX_PAGES):
            page, cursor = fetch(cursor)
            items += page
            if cursor in (None, "") or not page:
                return items[:MAX_ITEMS]
            if not isinstance(cursor, (str, int)) or cursor in seen or len(items) >= MAX_ITEMS:
                break
            seen.add(cursor)
        self.truncated = True
        return items[:MAX_ITEMS]


def mistral_models(reply, capability: str) -> list:
    out = []
    for item in rows(reply.get("data")):
        abilities = item.get("capabilities") or {}
        if abilities.get(capability) is not True or abilities.get("audio_transcription_realtime") is True:
            continue
        codes = (item.get(f"{capability}_capabilities") or {}).get("languages")
        record = model(item.get("id"), item.get("name"), codes)
        retires = text(item.get("deprecation"), 10)
        if record and retires:
            replacement = text(item.get("deprecation_replacement_model"), 60)
            record.update(deprecated=True,
                          note=f"Abschaltung {retires}" + (f", Ersatz: {replacement}" if replacement else ""))
        out.append(record)
    return out


# -- cache -----------------------------------------------------------------

class Cache:
    """One JSON file per stage in the profile. ``folder`` is resolved per call."""

    def __init__(self, folder: Callable[[], Path]):
        self.folder = folder

    @staticmethod
    def _mark(salt: str, credential: str) -> str:
        return hashlib.sha256(f"{salt}\0{credential}".encode("utf-8")).hexdigest()

    def read(self, stage: str, credential: str) -> Optional[dict]:
        try:
            path = self.folder() / f"{stage}.json"
            if path.stat().st_size > MAX_BYTES:
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
            if data["key"] != self._mark(data["salt"], credential):
                return None
            found = {"fetched_at": float(data["fetched_at"]), "truncated": data.get("truncated") is True}
            for kind in ("models", "voices"):
                found[kind] = None if data[kind] is None else rows(data[kind])
                if found[kind] and not all(valid_id(item.get("id")) for item in found[kind]):
                    return None
            return found
        except (OSError, ValueError, KeyError, TypeError, StageError, RecursionError):
            return None

    def write(self, stage: str, credential: str, data: Mapping[str, Any]) -> None:
        folder = self.folder()
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        salt = os.urandom(16).hex()
        body = json.dumps({"salt": salt, "key": self._mark(salt, credential), **data})
        if len(body) > MAX_BYTES:
            raise StageError("bad_response")
        handle, part = tempfile.mkstemp(prefix=".catalog-", dir=folder)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                out.write(body)
            os.replace(part, folder / f"{stage}.json")
        finally:
            if os.path.exists(part):
                os.unlink(part)


_lock = threading.Lock()


def refresh(cache: Cache, stage: str, credential: str, discover: Callable[[Client], Mapping[str, Any]],
            get: Callable, force: bool = False) -> None:
    """Fetch unless the cache is younger than TTL. A failure keeps the old cache."""
    with _lock:
        cached = cache.read(stage, credential)
        if cached and not force and 0 <= time.time() - cached["fetched_at"] < TTL:
            return
        client = Client(get)
        try:
            found = discover(client)
            data = {kind: found.get(kind) for kind in ("models", "voices")}
            for kind, value in data.items():
                if value is not None:
                    data[kind] = list({item["id"]: item for item in value if item}.values())[:MAX_ITEMS]
                    if not data[kind] and kind == "models":
                        raise StageError("bad_response")  # an empty model list is not an answer
        except StageError:
            raise
        except Exception as error:  # an unexpected reply shape; the message may quote it
            logger.warning("catalog of %s unreadable (%s)", stage, type(error).__name__)
            raise StageError("bad_response") from None
        try:
            cache.write(stage, credential, {**data, "fetched_at": time.time(), "truncated": client.truncated})
        except OSError:
            raise StageError("cache_unwritable") from None


# -- merging ---------------------------------------------------------------

def merge(curated: Iterable[Mapping[str, Any]], found: Optional[list], deprecated: Mapping[str, str],
          complete: bool) -> list[dict]:
    """Curated records first, in their order, then what else the vendor lists. ``complete``: a
    curated ID that is missing from the vendor's list is marked ``listed: False``."""
    out = {item["id"]: dict(item) for item in curated}
    for item in out.values():
        item["listed"] = found is None or not complete
    for item in sorted(found or [], key=lambda item: item["id"]):
        known = out.get(item["id"], {})
        merged = {**known, **{key: value for key, value in item.items() if value not in (None, "", [])}}
        merged["listed"] = True
        out[item["id"]] = merged
    for model_id, item in out.items():
        if model_id in deprecated:
            item["deprecated"] = True
            item.setdefault("note", deprecated[model_id])
        item.setdefault("languages", [])
        item.setdefault("name", model_id)
        item.setdefault("deprecated", False)
    return list(out.values())
