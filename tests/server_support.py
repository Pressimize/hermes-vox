"""A fake Sonora or CrispASR server on the loopback interface. Nothing here leaves this machine."""

import http.server
import json
import threading
import time


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass  # the client hung up on purpose


class FakeServer:
    """``route(path, ...)`` sets the answer; ``requests`` holds (method, path, headers, body)."""

    def __init__(self, case):
        fake = self
        self.requests, self.routes = [], {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def answer(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                fake.requests.append((self.command, self.path, dict(self.headers), body))
                reply, status, headers, delay = fake.routes.get(self.path.split("?")[0], (b"", 404, {}, 0))
                if callable(reply):
                    reply = reply(self.path)
                if isinstance(reply, dict):
                    reply = json.dumps(reply).encode()
                time.sleep(delay)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            do_GET = do_POST = answer

            def log_message(self, *args):
                pass

        server = _Server(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        case.addCleanup(server.server_close)
        case.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_address[1]}"

    def route(self, path, reply=b"", status=200, headers=None, delay=0):
        self.routes[path] = (reply, status, headers or {}, delay)

    @property
    def paths(self):
        return [path for _, path, _, _ in self.requests]
