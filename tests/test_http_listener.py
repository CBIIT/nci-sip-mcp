"""A local launcher transfers a continuously owned listener through the real CLI."""

import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import time
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from nci_sip_mcp import http_listener
from nci_sip_mcp.config import BASE_URL_VARIABLES, Settings

# Bound a refusal that must exit before serving. Keep at least 3x the slowest
# measured refusal (PR evidence); re-measure when the interpreter/platform changes.
FD_REFUSAL_SECONDS = 20
FD_HEALTH_SECONDS = 15
# The parent already accepts TCP. A short HTTP attempt lets us notice an exited child.
FD_HEALTH_ATTEMPT_SECONDS = 0.2


@contextmanager
def listener(family=socket.AF_INET):
    host = "::1" if family == socket.AF_INET6 else "127.0.0.1"
    with socket.socket(family, socket.SOCK_STREAM) as owned:
        owned.bind((host, 0))
        owned.listen()
        yield owned


def environment(directory, owned):
    host, port = owned.getsockname()[:2]
    clean = {key: value for key, value in os.environ.items() if not key.startswith("NCI_SIP_")}
    return (
        clean
        | dict.fromkeys(BASE_URL_VARIABLES.values(), "http://127.0.0.1:9")
        | {
            "NCI_SIP_UPSTREAM_MODE": "fixture",
            "NCI_SIP_DATA_DIR": directory,
            "NCI_SIP_TRANSPORT": "streamable-http",
            "NCI_SIP_HTTP_HOST": host,
            "NCI_SIP_HTTP_PORT": str(port),
            "NCI_SIP_HTTP_FD": str(owned.fileno()),
        }
    )


class InheritedListenerTest(unittest.TestCase):
    def test_cli_serves_the_listener_retained_by_its_launcher(self):
        """Given a retained listener, passing its FD serves HTTP without binding again."""
        for family in (socket.AF_INET, socket.AF_INET6):
            with self.subTest(family=family), listener(family) as owned:
                reply, errors = self.serve_owned(owned)
                self.assertEqual(reply, (200, {"status": "ok"}), errors)

    def serve_owned(self, owned):
        with TemporaryDirectory() as directory, Path(directory, "stderr").open("w+") as log:
            process = subprocess.Popen(
                [sys.executable, "-m", "nci_sip_mcp.cli", "serve"],
                env=environment(directory, owned),
                pass_fds=(owned.fileno(),),
                stdout=subprocess.DEVNULL,
                stderr=log,
            )
            try:
                host, port = owned.getsockname()[:2]
                reply = self.health(process, host, port)
                log.seek(0)
                return reply, log.read()
            finally:
                if process.poll() is None:
                    # The normal interrupt path lets the child flush subprocess coverage.
                    process.send_signal(signal.SIGINT)
                try:
                    process.wait(timeout=25)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                    raise

    @staticmethod
    def health(process, host, port):
        deadline = time.monotonic() + FD_HEALTH_SECONDS
        while process.poll() is None and (remaining := deadline - time.monotonic()) > 0:
            with closing(
                http.client.HTTPConnection(
                    host, port, timeout=min(remaining, FD_HEALTH_ATTEMPT_SECONDS)
                )
            ) as connection:
                try:
                    connection.request("GET", "/health")
                    response = connection.getresponse()
                    return response.status, json.loads(response.read())
                except OSError:
                    continue
        return None

    def test_invalid_descriptor_text_is_refused_before_serving(self):
        for descriptor in ("not-a-descriptor", "-1", "1.5"):
            with self.subTest(descriptor=descriptor), listener() as owned:
                with TemporaryDirectory() as directory:
                    result = subprocess.run(
                        [sys.executable, "-m", "nci_sip_mcp.cli", "serve"],
                        env=environment(directory, owned) | {"NCI_SIP_HTTP_FD": descriptor},
                        pass_fds=(owned.fileno(),),
                        capture_output=True,
                        text=True,
                        timeout=FD_REFUSAL_SECONDS,
                        check=False,
                    )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("NCI_SIP_HTTP_FD", result.stderr)
                self.assertEqual(result.stdout, "")

    def refused(self, owned, descriptor, inherited=(), **overrides):
        with TemporaryDirectory() as directory:
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "nci_sip_mcp.cli", "serve"],
                    env=environment(directory, owned)
                    | {"NCI_SIP_HTTP_FD": str(descriptor)}
                    | overrides,
                    pass_fds=inherited,
                    capture_output=True,
                    text=True,
                    timeout=FD_REFUSAL_SECONDS,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                # subprocess.run kills and reaps its child before raising this exception.
                self.fail(
                    "The server did not refuse the inherited listener "
                    f"within {FD_REFUSAL_SECONDS} seconds"
                )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        return result.stderr

    def test_a_closed_descriptor_is_refused_before_serving(self):
        with listener() as owned:
            # The descriptor is deliberately omitted from pass_fds, so exec closes it.
            self.assertIn("NCI_SIP_HTTP_FD", self.refused(owned, owned.fileno()))

    def test_a_file_descriptor_is_refused_before_serving(self):
        with (
            listener() as owned,
            TemporaryDirectory() as directory,
            Path(directory, "ordinary-file").open("w") as ordinary,
        ):
            self.assertIn(
                "NCI_SIP_HTTP_FD", self.refused(owned, ordinary.fileno(), (ordinary.fileno(),))
            )

    def test_a_unix_listener_is_refused_before_serving(self):
        with (
            listener() as owned,
            socket.socket(socket.AF_UNIX) as unix,
            TemporaryDirectory() as directory,
        ):
            unix.bind(str(Path(directory, "socket")))
            unix.listen()
            self.assertIn(
                "NCI_SIP_HTTP_FD must refer to an IPv4 or IPv6 socket",
                self.refused(owned, unix.fileno(), (unix.fileno(),)),
            )

    def test_a_datagram_socket_is_refused_before_serving(self):
        with socket.socket(type=socket.SOCK_DGRAM) as datagram:
            datagram.bind(("127.0.0.1", 0))
            self.assertIn(
                "NCI_SIP_HTTP_FD must refer to a TCP stream socket",
                self.refused(datagram, datagram.fileno(), (datagram.fileno(),)),
            )

    def test_a_bound_socket_that_is_not_listening_is_refused_before_serving(self):
        with socket.socket() as bound:
            bound.bind(("127.0.0.1", 0))
            self.assertIn("NCI_SIP_HTTP_FD", self.refused(bound, bound.fileno(), (bound.fileno(),)))

    def test_a_listener_at_another_host_is_refused_before_serving(self):
        with listener(socket.AF_INET6) as other:
            self.assertIn(
                "NCI_SIP_HTTP_FD",
                self.refused(
                    other, other.fileno(), (other.fileno(),), NCI_SIP_HTTP_HOST="127.0.0.1"
                ),
            )

    def test_a_listener_at_another_port_is_refused_before_serving(self):
        with listener() as configured, listener() as other:
            self.assertIn(
                "NCI_SIP_HTTP_FD", self.refused(configured, other.fileno(), (other.fileno(),))
            )

    def test_a_listener_at_another_address_in_the_same_family_is_refused_before_serving(self):
        with listener() as owned:
            self.assertIn(
                "NCI_SIP_HTTP_FD",
                self.refused(
                    owned,
                    owned.fileno(),
                    (owned.fileno(),),
                    NCI_SIP_HTTP_HOST="0.0.0.0",  # noqa: S104 - mismatched setting must be refused
                ),
            )

    def test_an_inherited_listener_cannot_be_silently_ignored_by_stdio(self):
        with listener() as owned:
            self.assertIn(
                "NCI_SIP_HTTP_FD",
                self.refused(owned, owned.fileno(), (owned.fileno(),), NCI_SIP_TRANSPORT="stdio"),
            )


INHERITANCE_PROBE = """
import json, os, subprocess, sys
from unittest.mock import patch
from nci_sip_mcp.config import Settings
from nci_sip_mcp.context import Context
from nci_sip_mcp.transport import run_http

async def observe(server, sockets=None):
    server.started = True
    descriptor = int(os.environ['NCI_SIP_HTTP_FD'])
    grandchild = subprocess.run(
        [sys.executable, '-c',
         'import socket, sys; socket.socket(fileno=int(sys.argv[1])).getsockname()',
         str(descriptor)],
        close_fds=False, capture_output=True, timeout=10, check=False,
    )
    print(json.dumps([os.get_inheritable(descriptor), grandchild.returncode]))

with patch('uvicorn.Server.serve', observe):
    settings = Settings.from_env()
    run_http(settings, Context(settings))
"""


class ListenerInheritanceTest(unittest.TestCase):
    def test_taken_listener_is_not_inherited_by_a_server_descendant(self):
        """Given exec's inherited FD, takeover clears it before serving or spawning."""
        with listener() as owned, TemporaryDirectory() as directory:
            result = subprocess.run(  # noqa: S603 - owned probe with this interpreter
                [sys.executable, "-c", INHERITANCE_PROBE],
                env=environment(directory, owned),
                pass_fds=(owned.fileno(),),
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [False, 1])


class ListenerValidationTest(unittest.TestCase):
    def test_darwin_reports_only_the_listen_state_as_listening(self):
        # Model the Darwin kernel option and one-byte result on Ubuntu too.
        darwin_socket = SimpleNamespace(
            IPPROTO_TCP=6, TCP_CONNECTION_INFO=262, SOL_SOCKET=65535, SO_ACCEPTCONN=2
        )
        with (
            patch.object(http_listener, "sys", SimpleNamespace(platform="darwin")),
            patch.object(http_listener, "socket", darwin_socket),
        ):
            for state, expected in ((b"\x00", False), (b"\x01", True), (b"\x04", False)):
                with self.subTest(state=state):
                    kernel = Mock()
                    kernel.getsockopt.return_value = state
                    self.assertIs(http_listener._is_listening(kernel), expected)
                    kernel.getsockopt.assert_called_once_with(6, 262, 1)

    def test_handover_requires_both_stream_type_and_tcp_protocol(self):
        for kind, protocol in (
            (socket.SOCK_STREAM, socket.IPPROTO_UDP),
            (socket.SOCK_DGRAM, socket.IPPROTO_TCP),
        ):
            with self.subTest(kind=kind, protocol=protocol):
                kernel = MagicMock(spec=socket.socket)
                kernel.family, kernel.type, kernel.proto = socket.AF_INET, kind, protocol
                kernel.getsockname.return_value = ("127.0.0.1", 8000)
                kernel.getsockopt.side_effect = lambda _level, _name, size=None: (
                    b"\x01" if size is not None else 1
                )
                with (
                    patch.object(socket, "socket", return_value=kernel),
                    self.assertRaisesRegex(ValueError, "must refer to a TCP stream socket"),
                    http_listener.inherited_listener(Settings(http_fd=18)),
                ):
                    pass
                kernel.__exit__.assert_called_once()

    def test_handover_refuses_a_kernel_socket_without_tcp_options(self):
        kernel = MagicMock(spec=socket.socket)
        kernel.family, kernel.type, kernel.proto = socket.AF_INET, socket.SOCK_STREAM, 0
        kernel.getsockname.return_value = ("127.0.0.1", 8000)

        def option(level, name, size=None):
            if (level, name) == (socket.IPPROTO_TCP, socket.TCP_NODELAY):
                raise OSError("not a TCP socket")
            return b"\x01" if size is not None else 1

        kernel.getsockopt.side_effect = option
        with (
            patch.object(socket, "socket", return_value=kernel),
            self.assertRaisesRegex(ValueError, "must match the configured TCP listener"),
            http_listener.inherited_listener(Settings(http_fd=18)),
        ):
            pass
        kernel.__exit__.assert_called_once()
