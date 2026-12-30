"""Fake vendor HTTP and profile secrets for the cloud tests. Nothing here reaches a network."""

import io
import json
import os
import sys
import types
import urllib.error
from unittest import mock

SECRET = "sk-test-SECRET"
KEYS = ("GROQ_API_KEY", "MISTRAL_API_KEY", "OPENROUTER_API_KEY", "FISH_API_KEY", "ELEVENLABS_API_KEY",
        "EDGE_TTS_PROXY", "SONORA_API_KEY", "CRISPASR_API_KEY")


class Reply(io.BytesIO):
    def __init__(self, body: bytes, length=0):
        super().__init__(body)
        self.length = length


class Opener:
    """Answers every request with the next of *replies*: bytes, a dict (as JSON), an HTTP
    status (int) or an exception. The last one repeats."""

    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []

    def open(self, request, timeout=None):
        self.requests.append(request)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, int):
            raise urllib.error.HTTPError(request.full_url, reply, "body " + SECRET, {}, io.BytesIO(SECRET.encode()))
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, dict):
            reply = json.dumps(reply).encode()
        return reply if isinstance(reply, Reply) else Reply(reply)


def profile(case, **secrets):
    """Bind a Hermes-like profile secret scope holding only *secrets*; the process environment
    holds other values that must never be used."""
    scope = types.ModuleType("agent.secret_scope")
    scope.get_secret = lambda name, default=None: secrets.get(name, default)
    for patcher in (mock.patch.dict(sys.modules, {"agent.secret_scope": scope}),
                    mock.patch.dict(os.environ, {name: "other-profile" for name in KEYS})):
        patcher.start()
        case.addCleanup(patcher.stop)
