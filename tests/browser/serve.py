"""Start an installed Hermes dashboard that cannot leave this machine. Usage: serve.py HERMES_AGENT_DIR PORT

The home, token and login settings come from the environment and config the test runner prepared.
"""
import socket
import sys

LOOPBACK = {"127.0.0.1", "::1", "localhost", None, ""}
_connect, _connect_ex, _resolve = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo


def _local(address):
    if isinstance(address, tuple) and address[0] not in LOOPBACK:
        raise OSError("outbound network is blocked in the browser tests")


def connect(self, address):
    _local(address)
    return _connect(self, address)


def connect_ex(self, address):
    _local(address)
    return _connect_ex(self, address)


def getaddrinfo(host, *args, **kwargs):
    _local((host.decode() if isinstance(host, bytes) else host,))
    return _resolve(host, *args, **kwargs)


socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo = connect, connect_ex, getaddrinfo

sys.path.insert(0, sys.argv[1])
from hermes_cli.plugins import discover_plugins  # noqa: E402
from hermes_cli.web_server import start_server  # noqa: E402

# As `hermes dashboard` does: sign-in providers must be registered before the server binds.
discover_plugins(force=True)

start_server(host="127.0.0.1", port=int(sys.argv[2]), open_browser=False)
