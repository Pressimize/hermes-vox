"""The shared HTTPS transport, against a server on the loopback interface."""

import http.server
import importlib
import json
import threading
import time
import unittest

import support

PACKAGE = support.plugin.__name__
cloud = importlib.import_module(f"{PACKAGE}.cloud")
StageError = importlib.import_module(f"{PACKAGE}.routing").StageError


class Handler(http.server.BaseHTTPRequestHandler):
    seen: list = []

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        Handler.seen.append((self.path, self.headers.get("Authorization")))
        if self.path == "/redirect":
            self.send_response(307)
            self.send_header("Location", "/stolen")
            self.end_headers()
        elif self.path == "/truncated":
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b"half")
            self.close_connection = True
        elif self.path == "/slow":
            time.sleep(0.5)
        else:
            self.send_response(int(self.path.strip("/") or 200))
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass  # the client hung up on purpose


class TransportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = Server(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        # No environment proxy between the test and its own server.
        import urllib.request

        cls.opener = urllib.request.build_opener(cloud._NoRedirect, urllib.request.ProxyHandler({}))

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def status(self, path, timeout=5.0, key="Bearer k", cancel=None):
        try:
            cloud.post(self.opener, self.base + path, headers={"Authorization": key}, body=b"x",
                       timeout=timeout, cancel=cancel)
        except StageError as error:
            self.assertIsNone(error.__cause__)
            return error.status
        return "ok"

    def test_statuses(self):
        expected = {"/200": "ok", "/401": "auth", "/403": "auth", "/402": "quota", "/429": "rate_limited",
                    "/422": "rejected", "/500": "server_error", "/truncated": "bad_response"}
        self.assertEqual({path: self.status(path) for path in expected}, expected)

    def test_redirects_are_not_followed(self):
        Handler.seen.clear()
        self.assertEqual(self.status("/redirect"), "rejected")
        self.assertEqual([path for path, _ in Handler.seen], ["/redirect"])

    def test_timeout_and_cancel(self):
        started = time.monotonic()
        self.assertEqual(self.status("/slow", timeout=0.1), "timeout")
        self.assertLess(time.monotonic() - started, 0.45)
        cancel = threading.Event()
        cancel.set()
        Handler.seen.clear()
        self.assertEqual(self.status("/200", cancel=cancel), "timeout")
        self.assertEqual(Handler.seen, [])

    def test_a_key_with_a_line_break_is_refused_without_quoting_it(self):
        self.assertEqual(self.status("/200", key="Bearer a\nb"), "invalid_config")

    def test_multipart_and_json_field(self):
        content_type, body = cloud.multipart([("model", "m"), ("t", "ä"), ("t", "b")], "file", "audio.wav",
                                             "audio/wav", b"\x00data")
        boundary = content_type.split("boundary=")[1].encode()
        self.assertEqual(body.count(b"--" + boundary), 5)
        self.assertIn(b'name="t"\r\n\r\n\xc3\xa4', body)
        self.assertIn(b'filename="audio.wav"\r\nContent-Type: audio/wav\r\n\r\n\x00data', body)
        for reply in (b"", b"<html>", b"[]", b"null", json.dumps({"text": 1}).encode(), b"\xff"):
            with self.assertRaises(StageError) as caught:
                cloud.json_field(reply, "text")
            self.assertEqual(caught.exception.status, "bad_response")


if __name__ == "__main__":
    unittest.main()
