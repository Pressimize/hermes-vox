"""Address rules and transport of the own-server stages. This file is identical in hermes-verba and hermes-vox."""

import importlib
import os
import socket
import time
import unittest
from unittest import mock

import support
from cloud_support import SECRET, profile
from server_support import FakeServer

PACKAGE = support.plugin.__name__
selfhosted = importlib.import_module(f"{PACKAGE}.selfhosted")
StageError = importlib.import_module(f"{PACKAGE}.routing").StageError
routing = importlib.import_module(f"{PACKAGE}.routing")

OWN = "sonora" if PACKAGE == "vox" else "crispasr"
KEY = "SONORA_API_KEY" if PACKAGE == "vox" else "CRISPASR_API_KEY"


class AddressTest(unittest.TestCase):
    def test_accepted_and_normalized(self):
        expected = {
            "http://127.0.0.1:8080": "http://127.0.0.1:8080", "http://10.1.2.3:8000/": "http://10.1.2.3:8000",
            "http://192.168.1.2/v1": "http://192.168.1.2", "http://100.101.102.103:1/v1/": "http://100.101.102.103:1",
            "http://[fd00::5]:80/speech": "http://[fd00::5]:80/speech", "http://speech.lan": "http://speech.lan",
            "https://speech.example.org/own/v1": "https://speech.example.org/own", "https://93.184.216.34": "https://93.184.216.34",
        }
        self.assertEqual({url: selfhosted.base_url(url) for url in expected}, expected)

    def test_refused(self):
        for url in (None, 1, "", "speech.lan:8080", "ftp://10.0.0.1", "file:///etc/passwd", "http://",
                    "http://8.8.8.8", "http://169.254.169.254", "http://0.0.0.0:80", "http://[fe80::1]",
                    "http://[::ffff:8.8.8.8]", f"http://user:{SECRET}@10.0.0.1", "https://token@speech.lan",
                    "https://speech.lan?key=x", "https://speech.lan#x", "https://speech.lan:99999",
                    "https://speech .lan", "https://speech.lan\\@evil.example", "https://spéech.lan",
                    "https://speech.lan\r\nX: 1"):
            self.assertEqual(selfhosted.base_url(url), "", url)


class StageTest(unittest.TestCase):
    def setUp(self):
        self.stage = support.plugin.STAGES[OWN].__class__()
        self.server = FakeServer(self)
        profile(self, **{KEY: SECRET, "MISTRAL_API_KEY": "vendor-" + SECRET,
                         KEY.split("_")[0] + "_SECOND": "second"})

    def send(self, url=None, timeout=5.0, **options):
        """One POST as the stage sends it, to the entry's address with the entry's key."""
        options = dict({"base_url": url or self.server.url}, **options)
        try:
            self.stage.post(self.stage.server(options) + "/v1/x",
                            {"Authorization": f"Bearer {self.stage.key(options)}"}, ("text/plain", b"content"),
                            timeout, None)
        except StageError as error:
            self.assertNotIn(SECRET, str(error))
            return error.status
        return "ok"

    def test_key_reference(self):
        self.server.route("/v1/x", b"ok")
        self.assertEqual(self.send(), "ok")
        self.assertEqual(self.send(key_env=KEY.split("_")[0] + "_SECOND"), "ok")
        self.assertEqual([headers["Authorization"] for _, _, headers, _ in self.server.requests],
                         [f"Bearer {SECRET}", "Bearer second"])
        # Never another service's key, whatever the entry says.
        for name in ("MISTRAL_API_KEY", "PATH", "", None):
            self.server.requests.clear()
            status = self.send(key_env=name)
            self.assertEqual((status, len(self.server.requests)), ("ok", 1) if not name else ("invalid_config", 0), name)
        self.assertEqual(self.send(key_env=KEY.split("_")[0] + "_ABSENT"), "no_key")

    def test_statuses_and_no_redirects(self):
        other = FakeServer(self)
        other.route("/v1/x", b"ok")
        for status, expected in ((401, "auth"), (429, "rate_limited"), (503, "server_error"), (504, "server_error"),
                                 (422, "rejected")):
            self.server.route("/v1/x", SECRET.encode(), status)
            self.assertEqual(self.send(), expected)
        for status in (301, 302, 307, 308):
            self.server.route("/v1/x", status=status, headers={"Location": other.url + "/v1/x"})
            self.assertEqual(self.send(), "rejected")
        self.assertEqual(other.requests, [])

    def test_environment_proxies_are_ignored(self):
        proxy = FakeServer(self)
        self.server.route("/v1/x", b"ok")
        names = ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy")
        with mock.patch.dict(os.environ, {name: proxy.url for name in names}):
            self.assertEqual(self.send(), "ok")
        self.assertEqual((proxy.requests, len(self.server.requests)), ([], 1))

    def test_timeout(self):
        self.server.route("/v1/x", b"ok", delay=0.5)
        started = time.monotonic()
        self.assertEqual(self.send(timeout=0.1), "timeout")
        self.assertLess(time.monotonic() - started, 0.45)

    def test_plain_http_never_goes_to_a_public_address(self):
        def resolve(*addresses):
            return lambda host, port, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in addresses]

        for addresses in (("93.184.216.34",), ("10.0.0.1", "93.184.216.34"), ()):
            with mock.patch.object(socket, "getaddrinfo", resolve(*addresses)), \
                    mock.patch.object(socket, "create_connection") as connect:
                self.assertEqual(self.send("http://speech.lan"), "insecure_url", addresses)
                connect.assert_not_called()
        # The checked address is the one connected to.
        with mock.patch.object(socket, "getaddrinfo", resolve("10.0.0.7")), \
                mock.patch.object(socket, "create_connection", side_effect=ConnectionRefusedError) as connect:
            self.assertEqual(self.send("http://speech.lan:81"), "network")
        self.assertEqual(connect.call_args.args[0], ("10.0.0.7", 81))

    def test_the_stage_needs_its_opt_in(self):
        entry = {"stage": OWN, "enabled": True, "base_url": self.server.url}
        stages = {OWN: self.stage}
        self.assertEqual(routing.gate(entry, stages, True), "blocked_local_only")
        self.assertEqual(routing.gate(entry, stages, False), "needs_opt_in")
        self.assertEqual(routing.gate(dict(entry, cloud_opt_in=True), stages, False), "")

    def test_available_needs_address_and_key(self):
        entry = {"stage": OWN, "enabled": True, "cloud_opt_in": True, "base_url": self.server.url}
        router = routing.Router({OWN: self.stage})
        with mock.patch.object(type(self.stage), "is_available", lambda self: True):
            for change, expected in (({}, True), ({"base_url": ""}, False), ({"base_url": "http://8.8.8.8"}, False),
                                     ({"key_env": "MISTRAL_API_KEY"}, False)):
                settings = {"local_only": False, "chain": [dict(entry, **change)]}
                self.assertEqual(router.available(settings), expected, change)
        self.assertEqual(self.server.requests, [])


if __name__ == "__main__":
    unittest.main()
