"""Shared transport for cloud stages: profile secrets, bounded HTTPS, sanitized failures.

Vendor endpoints are fixed in code, so a key only ever goes to its own vendor; the user's own
server is handled in ``selfhosted.py``. Redirects are not
followed (they would forward the key). Failures carry a status word only, never a response
body, URL, header or exception text.
Model and voice discovery sits in ``catalogs.py``.

``cloud.py`` is identical in hermes-verba and hermes-vox.
"""

from __future__ import annotations

import http.client
import json
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Mapping, Optional

from . import catalogs
from .routing import StageError

MAX_RESPONSE_BYTES = 32 * 1024 * 1024


def secret(name: str) -> str:
    """The active profile's value of *name*, or "". Resolved per call, never cached."""
    try:
        from agent.secret_scope import get_secret
    except ImportError:  # outside Hermes (tests)
        get_secret = os.environ.get
    return str(get_secret(name) or "").strip()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def default_opener():
    return urllib.request.build_opener(_NoRedirect)


def _status(code: int) -> str:
    if code in (401, 403):
        return "auth"
    if code == 402:
        return "quota"
    if code == 429:
        return "rate_limited"
    return "server_error" if code >= 500 else "rejected"


def post(opener, url: str, *, headers: Mapping[str, str], body: bytes, timeout: float,
         cancel: Optional[threading.Event] = None) -> bytes:
    """One POST, no retries: the chain's next stage is the retry."""
    return _send(opener, url, headers, body, timeout, cancel, MAX_RESPONSE_BYTES)


def get(opener, url: str, *, headers: Mapping[str, str], timeout: float, limit: int) -> bytes:
    """One GET of a catalog."""
    return _send(opener, url, headers, None, timeout, None, limit)


def _send(opener, url, headers, body, timeout, cancel, limit) -> bytes:
    deadline = time.monotonic() + timeout

    def check() -> float:
        left = deadline - time.monotonic()
        if (cancel is not None and cancel.is_set()) or left <= 0:
            raise StageError("timeout")
        return left

    try:
        request = urllib.request.Request(url, data=body, method="GET" if body is None else "POST",
                                         headers={"User-Agent": "hermes-plugin", **headers})
        with opener.open(request, timeout=check()) as response:
            parts, size = [], 0
            while True:
                check()
                block = response.read1(65536)
                if not block:
                    break
                size += len(block)
                if size > limit:
                    raise StageError("bad_response")
                parts.append(block)
            if getattr(response, "length", None):  # closed before Content-Length
                raise StageError("bad_response")
        return b"".join(parts)
    except urllib.error.HTTPError as error:
        error.close()
        raise StageError(_status(error.code)) from None
    except TimeoutError:
        raise StageError("timeout") from None
    except (OSError, http.client.HTTPException):
        raise StageError("network") from None
    except ValueError:  # e.g. a key with a line break; the message would contain it
        raise StageError("invalid_config") from None


def json_body(value: Mapping[str, Any]) -> tuple[str, bytes]:
    return "application/json", json.dumps(value).encode("utf-8")


def multipart(fields: list, name: str, filename: str, mime: str, data: bytes) -> tuple[str, bytes]:
    """(content type, body) of text *fields* [(name, value)] plus one file."""
    boundary = uuid.uuid4().hex
    out = []
    for key, value in fields:
        out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode("utf-8"))
    out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
               f"Content-Type: {mime}\r\n\r\n".encode("utf-8") + data + b"\r\n")
    out.append(f"--{boundary}--\r\n".encode("ascii"))
    return f"multipart/form-data; boundary={boundary}", b"".join(out)


def json_field(reply: bytes, key: str) -> str:
    """The string *key* of a JSON object reply."""
    try:
        value = json.loads(reply.decode("utf-8"))[key]
    except (ValueError, KeyError, TypeError, IndexError):
        raise StageError("bad_response") from None
    if not isinstance(value, str):
        raise StageError("bad_response")
    return value


class CloudStage:
    """Base of a remote stage. ``models`` is the curated allowlist: vendors differ in IDs, and some
    silently serve (and bill) another model for an unknown one. A model the vendor's own catalog
    lists for this key is accepted too (``catalogs.py``)."""

    remote = True
    name = ""  # the stage's name, which is also its cache file
    key_name = ""
    models: Mapping[str, Any] = {}
    default_model = ""
    deprecated: Mapping[str, str] = {}  # model -> German note, for vendors whose API does not say
    discovers: tuple = ()  # of "models" and "voices": what the vendor has an endpoint for

    def __init__(self, opener=None, cache: Optional[catalogs.Cache] = None):
        self._opener = opener
        self._cache = cache

    def is_available(self) -> bool:
        return bool(secret(self.key_name))

    def key(self) -> str:
        value = secret(self.key_name)
        if not value:
            raise StageError("no_key")
        return value

    # -- catalog -----------------------------------------------------------

    def credential(self, options: Optional[Mapping[str, Any]] = None) -> str:
        """What discovery needs, and what the cache is bound to; "" if it is missing."""
        return secret(self.key_name)

    def describe(self, model_id: str) -> dict:
        """What the curated list knows about a model beyond its ID."""
        return {}

    def curated_voices(self) -> list:
        return []

    def discover(self, client: catalogs.Client, credential: str) -> dict:
        """``{"models": records or None, "voices": records or None}`` as the vendor reports them."""
        return {}

    def _cached(self, options) -> Optional[dict]:
        credential = self.credential(options)
        return self._cache.read(self.name, credential) if self._cache and credential else None

    def catalog(self, options: Optional[Mapping[str, Any]] = None) -> dict:
        """Curated and cached entries. Never uses the network."""
        cached = self._cached(options) or {}
        curated = [catalogs.model(model_id, **self.describe(model_id)) for model_id in self.models]
        found = cached.get("models")
        models = catalogs.merge(curated, found, self.deprecated, not cached.get("truncated"))
        voices = catalogs.merge(self.curated_voices(), cached.get("voices"), {}, False)
        fetched = cached.get("fetched_at")
        return {"models": [item for item in models if catalogs.speaks(item)],
                "voices": [item for item in voices if catalogs.speaks(item)],
                "discovery": list(self.discovers), "fetched_at": fetched,
                "stale": fetched is not None and not 0 <= time.time() - fetched < catalogs.TTL,
                "truncated": cached.get("truncated", False)}

    def refresh_catalog(self, options: Optional[Mapping[str, Any]] = None, force: bool = False) -> None:
        """Ask the vendor. The caller has checked that the profile opted this stage in."""
        if not self.discovers or not self._cache:
            return
        credential = self.credential(options)
        if not credential:
            raise StageError("no_proxy" if self.name == "edge" else "no_key")
        opener = self.opener()
        catalogs.refresh(
            self._cache, self.name, credential, lambda client: self.discover(client, credential),
            lambda url, headers, timeout, limit: get(opener, url, headers=headers, timeout=timeout, limit=limit),
            force)

    def info(self, requested: Any, language: Optional[str] = None,
             options: Optional[Mapping[str, Any]] = None) -> dict:
        """The record of the model to use. An expired cache still counts: speaking must not stop
        because nobody refreshed the list."""
        chosen = requested or self.default_model
        if not isinstance(chosen, str):
            raise StageError("unsupported_model")
        record = next((item for item in self.catalog(options)["models"] if item["id"] == chosen), None)
        if record is None:
            raise StageError("unsupported_model")
        if language and not catalogs.speaks(record, language):
            raise StageError("unsupported_language")
        return record

    def model(self, requested: Any, language: Optional[str] = None,
              options: Optional[Mapping[str, Any]] = None) -> str:
        return self.info(requested, language, options)["id"]

    def opener(self):
        return self._opener or default_opener()

    def post(self, url: str, headers: Mapping[str, str], payload: tuple[str, bytes], timeout, cancel) -> bytes:
        content_type, body = payload
        return post(self.opener(), url,
                    headers={"Content-Type": content_type, **headers}, body=body,
                    timeout=timeout, cancel=cancel)
