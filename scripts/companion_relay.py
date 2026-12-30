"""Fixed local admin ingress for engines that cannot publish an internal-network port."""

from __future__ import annotations

import json
import select
import socket
import socketserver
import sys
import threading
import time
from contextlib import suppress
from typing import Any

from scripts.processes import exit_on_sigterm


def transfer(incoming: socket.socket, outgoing: socket.socket) -> None:
    streams = (incoming, outgoing)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        readable, _, _ = select.select(streams, (), (), 5)
        if not readable:
            return
        for source in readable:
            data = source.recv(65536)
            if not data:
                return
            destination = outgoing if source is incoming else incoming
            destination.sendall(data)


class Relay(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        self.request.settimeout(5)
        # Never derive a destination from request bytes, headers or environment variables.
        with socket.create_connection(("administration", 8081), timeout=5) as target:
            transfer(self.request, target)


# Allow a browser's usual six connections plus two more. The relay, probe process and
# reserved probe worker take three more tasks; recheck against compose.local.yaml's 16.
MAX_CONNECTIONS = 8


class RelayFullError(Exception):
    """All connections the relay may hold are open."""


class Server(socketserver.ThreadingTCPServer):
    # One thread for each connection, so an idle one delays nobody. A connection above the bound
    # is closed and reported by handle_error.
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, *arguments: Any, limit: int = MAX_CONNECTIONS) -> None:
        self._free = threading.BoundedSemaphore(limit)
        super().__init__(*arguments)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._free.acquire(blocking=False):
            raise RelayFullError
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._free.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._free.release()

    def handle_error(self, request: Any, client_address: Any) -> None:
        del request, client_address
        print(
            json.dumps(
                {"event": "admin_relay_failed", "errorType": type(sys.exception()).__name__}
            ),
            flush=True,
        )


def main() -> None:
    exit_on_sigterm()
    # A rootless forwarder can present ordinary clients as loopback peers. Reserve
    # the probe worker by listener instead, without adding another accept thread.
    with (
        Server(("0.0.0.0", 8081), Relay) as clients,  # noqa: S104
        Server(("127.0.0.1", 8082), Relay, limit=1) as probe,
        suppress(KeyboardInterrupt),
    ):
        clients.timeout = probe.timeout = 0
        while True:
            ready, _, _ = select.select((clients, probe), (), ())
            for listener in ready:
                listener.handle_request()


if __name__ == "__main__":
    main()
