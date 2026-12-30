"""Stages that talk to the user's own server (Sonora, CrispASR).

The address comes from the profile's chain entry (``base_url``), the key from its secret storage. Such a
stage is a remote stage: local-only blocks it and it needs its own opt-in. Environment proxies are ignored
and redirects are not followed, so key and content reach the configured address only. Plain HTTP is used
only if every address of the host is loopback or private, and the connection goes to a checked address.

``selfhosted.py`` is identical in hermes-verba and hermes-vox.
"""

from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import urllib.parse
import urllib.request
from typing import Any, Mapping, Optional

from . import catalogs
from .cloud import CloudStage, _NoRedirect, secret
from .routing import StageError

# loopback, RFC 1918, the shared range overlay networks such as Tailscale use, IPv6 unique local
_PRIVATE = tuple(map(ipaddress.ip_network, (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "::1/128", "fc00::/7")))


def private(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return any(ip.version == network.version and ip in network for network in _PRIVATE)


def base_url(value: Any) -> str:
    """The normalized server address (without ``/v1``), or "" if it is none we would send a key to."""
    if not isinstance(value, str) or len(value) > 500 or not value.isascii() or not value.isprintable() \
            or any(c in value for c in " \\?#"):
        return ""
    try:
        parts = urllib.parse.urlsplit(value)
        parts.port  # raises on a bad port
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        return ""
    if parts.scheme == "http":
        try:
            ipaddress.ip_address(parts.hostname)
        except ValueError:
            pass  # a name: its addresses are checked when connecting
        else:
            if not private(parts.hostname):
                return ""
    path = parts.path.rstrip("/")
    return f"{parts.scheme}://{parts.netloc}{path[:-3] if path.endswith('/v1') else path}"


class _PrivateConnection(http.client.HTTPConnection):
    """Plain HTTP carries key and content readably: to private addresses only. The name is resolved
    once and the connection goes to what was checked."""

    def connect(self) -> None:
        found = [info[4][0] for info in socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)]
        if not found or not all(map(private, found)):
            raise StageError("insecure_url")
        for number, address in enumerate(found, 1):
            try:
                self.sock = socket.create_connection((address, self.port), self.timeout)
                return
            except OSError:
                if number == len(found):
                    raise


class _PrivateHTTP(urllib.request.HTTPHandler):
    def http_open(self, request):
        return self.do_open(_PrivateConnection, request)


def direct_opener():
    """No proxy, no redirects; HTTPS verifies certificates as usual."""
    return urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}), _PrivateHTTP)


class SelfHosted(CloudStage):
    """A stage of the user's own server. Its models are whatever that server has: any valid ID is
    accepted, the cached catalog only adds names and languages."""

    self_hosted = True
    key_pattern = ""  # names a chain entry may refer to: never another service's key

    def server(self, options: Optional[Mapping[str, Any]]) -> str:
        configured = (options or {}).get("base_url")
        url = base_url(configured)
        if not url:
            raise StageError("invalid_config" if configured else "no_url")
        return url

    def key(self, options: Optional[Mapping[str, Any]] = None) -> str:
        name = (options or {}).get("key_env") or self.key_name
        if not isinstance(name, str) or not re.fullmatch(self.key_pattern, name):
            raise StageError("invalid_config")
        value = secret(name)
        if not value:
            raise StageError("no_key")
        return value

    def is_available(self) -> bool:
        return True  # nothing to probe offline; address and key belong to the entry (``configured``)

    def configured(self, entry: Optional[Mapping[str, Any]]) -> bool:
        try:
            self.server(entry)
            self.key(entry)
        except StageError:
            return False
        return True

    def credential(self, options: Optional[Mapping[str, Any]] = None) -> str:
        """Address and key: a cached catalog counts only for both."""
        return f"{self.server(options)}\n{self.key(options)}" if self.configured(options) else ""

    def opener(self):
        return self._opener or direct_opener()

    def refresh_catalog(self, options: Optional[Mapping[str, Any]] = None, force: bool = False) -> None:
        self.server(options)  # report which of the two is wrong
        self.key(options)
        super().refresh_catalog(options, force)

    def info(self, requested: Any, language: Optional[str] = None,
             options: Optional[Mapping[str, Any]] = None) -> dict:
        chosen = requested or self.default_model
        if not catalogs.valid_id(chosen):
            raise StageError("unsupported_model")
        record = next((item for item in self.catalog(options)["models"] if item["id"] == chosen), None) \
            or catalogs.model(chosen)
        if language and not catalogs.speaks(record, language):
            raise StageError("unsupported_language")
        return record
