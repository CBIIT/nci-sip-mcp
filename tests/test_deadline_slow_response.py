import socket
import threading
import time

from fakes import ServerTestCase
from nci_sip_mcp.bounds import CallDeadlineError, deadline_scope

# Room to connect on a busy computer: 0.3 s was once over before the call had connected.
DEADLINE_SECONDS = 1.0
DRIP_SECONDS = 0.05
# Long enough to tell a bounded wait from one that follows the source.
SOURCE_SECONDS = 10.0

JSON = b"Content-Type: application/json\r\n"
CHUNKED = b"HTTP/1.1 200 OK\r\n" + JSON + b"Transfer-Encoding: chunked\r\n\r\n"


class SlowSource:
    """A real socket that starts with `start + drip` and repeats `drip` until the client leaves."""

    def __init__(self, start: bytes, drip: bytes) -> None:
        self.start, self.drip = start, drip
        self.stopped = threading.Event()
        self.sent_framing = threading.Event()
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.listener.settimeout(5)
        self.url = f"http://127.0.0.1:{self.listener.getsockname()[1]}"
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self) -> SlowSource:
        self.thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stopped.set()
        self.thread.join(10)
        self.listener.close()

    def _serve(self) -> None:
        connection, _ = self.listener.accept()
        with connection:
            connection.recv(65536)
            end = time.monotonic() + SOURCE_SECONDS
            try:
                # The first drip puts bytes into the target phase, even when start is empty.
                connection.sendall(self.start + self.drip)
                self.sent_framing.set()
                while time.monotonic() < end and not self.stopped.wait(DRIP_SECONDS):
                    connection.sendall(self.drip)
            except OSError:
                return


class SlowResponseDeadlineTest(ServerTestCase):
    def test_the_deadline_ends_a_response_whose_framing_arrives_slowly(self):
        cases = {
            "headers": (b"HTTP/1.1 200 OK\r\n", b"X-Slow: 1\r\n"),
            "interim answers": (b"", b"HTTP/1.1 100 Continue\r\n\r\n"),
            "chunk size": (CHUNKED, b"0"),
            "trailers": (CHUNKED + b"2\r\n[]\r\n0\r\n", b"X-Slow: 1\r\n"),
            "error body framing": (CHUNKED.replace(b"200 OK", b"400 Bad Request"), b"0"),
        }
        for name, (start, drip) in cases.items():
            with self.subTest(name), SlowSource(start, drip) as source:
                client = self.client(source, timeout_seconds=2, max_attempts=1, sleep=time.sleep)
                began = time.monotonic()
                with deadline_scope(DEADLINE_SECONDS), self.assertRaises(CallDeadlineError):
                    client.get_json("/slow")
                self.assertLess(time.monotonic() - began, SOURCE_SECONDS / 2)
                self.assertTrue(source.sent_framing.is_set(), "slow response framing was not sent")
