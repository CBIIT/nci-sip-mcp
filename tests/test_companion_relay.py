"""The local ingress relay transfers bytes only to its fixed administration service."""

import json
import select
import socket
import threading
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from http.client import HTTPResponse
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import yaml
from scripts.companion_relay import Relay, Server, main, transfer

ROOT = Path(__file__).resolve().parents[1]


class CompanionRelayTest(unittest.TestCase):
    def sockets(self):
        streams = socket.socketpair() + socket.socketpair()
        for stream in streams:
            self.addCleanup(stream.close)
            stream.settimeout(0.1)
        return streams

    def test_idle_connection_returns_without_forwarding_or_waiting_again(self):
        client, incoming, outgoing, target = self.sockets()
        with patch(
            "scripts.companion_relay.select.select",
            side_effect=[([], [], []), AssertionError("Idle connection waited again")],
        ):
            transfer(incoming, outgoing)
        client.sendall(b"late request")
        with self.assertRaises(TimeoutError):
            target.recv(1024)

    def test_continuous_activity_cannot_extend_the_absolute_connection_deadline(self):
        client, incoming, outgoing, target = self.sockets()
        client.sendall(b"first request")
        with (
            patch("scripts.companion_relay.time.monotonic", side_effect=[0, 1, 16]),
            patch(
                "scripts.companion_relay.select.select",
                side_effect=[([incoming], [], []), AssertionError("Deadline was ignored")],
            ),
        ):
            transfer(incoming, outgoing)
        self.assertEqual(target.recv(1024), b"first request")
        client.sendall(b"after deadline")
        with self.assertRaises(TimeoutError):
            target.recv(1024)

    def test_bidirectional_bytes_are_preserved_and_eof_stops_owned_connection(self):
        client, incoming = socket.socketpair()
        outgoing, target = socket.socketpair()
        for stream in (client, incoming, outgoing, target):
            self.addCleanup(stream.close)
            stream.settimeout(2)
        thread = threading.Thread(target=transfer, args=(incoming, outgoing), daemon=True)
        thread.start()
        client.sendall(b"GET /health HTTP/1.0\r\nHost: localhost:8081\r\n\r\n")
        self.assertIn(b"Host: localhost:8081", target.recv(1024))
        target.sendall(b"HTTP/1.0 200 OK\r\n\r\nhealthy")
        self.assertIn(b"healthy", client.recv(1024))
        target.close()
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())

    def test_connection_failure_is_private_and_next_request_is_served(self):
        output, errors = StringIO(), StringIO()
        outgoing, target = socket.socketpair()
        self.addCleanup(outgoing.close)
        self.addCleanup(target.close)
        target.sendall(b"HTTP/1.0 200 OK\r\n\r\nhealthy")
        with Server(("127.0.0.1", 0), Relay) as server:
            server.timeout = 2

            def serve():
                server.handle_request()
                server.handle_request()

            with (
                redirect_stdout(output),
                redirect_stderr(errors),
                patch(
                    "scripts.companion_relay.socket.create_connection",
                    side_effect=[ConnectionRefusedError("PRIVATE-CANARY"), outgoing],
                ),
            ):
                thread = threading.Thread(target=serve, daemon=True)
                thread.start()
                self.addCleanup(thread.join, 3)
                for expected in (b"", b"HTTP/1.0 200 OK\r\n\r\nhealthy"):
                    with socket.socket() as client:
                        client.settimeout(3)
                        client.connect(server.server_address)
                        with client.makefile("rb") as response:
                            self.assertEqual(response.read(len(expected) or 1), expected)
                thread.join(timeout=3)
            self.assertFalse(thread.is_alive())
        self.assertEqual(
            json.loads(output.getvalue()),
            {"event": "admin_relay_failed", "errorType": "ConnectionRefusedError"},
        )
        self.assertEqual(errors.getvalue(), "")

    @contextmanager
    def running_relay(self, finished):
        # Run the real accept loop, substituting OS-assigned ports for the two fixed ports.
        listeners = {}
        listening, stopping = threading.Event(), threading.Event()
        real_select = select.select

        class ObservedServer(Server):
            def __init__(self, address, handler, **kwargs):
                super().__init__(("127.0.0.1", 0), handler, **kwargs)
                listeners[address] = self

            def process_request_thread(self, request, client_address):
                super().process_request_thread(request, client_address)
                if self is listeners[("0.0.0.0", 8081)]:  # noqa: S104
                    finished.set()

        def wait(readers, write, errors, timeout=None):
            if timeout is not None:  # Keep idle clients open throughout the test.
                return real_select(readers, write, errors, 60)
            listening.set()
            if stopping.is_set():
                raise KeyboardInterrupt
            return real_select(readers, write, errors, 0.05)

        with (
            patch("scripts.companion_relay.Server", ObservedServer),
            patch("scripts.companion_relay.exit_on_sigterm"),
            patch("scripts.companion_relay.select.select", wait),
        ):
            thread = threading.Thread(target=main, daemon=True)
            thread.start()
            try:
                self.assertTrue(listening.wait(10))
                yield listeners[("0.0.0.0", 8081)], listeners[("127.0.0.1", 8082)]  # noqa: S104
            finally:
                stopping.set()
                thread.join(10)
                self.assertFalse(thread.is_alive())

    def test_open_connections_leave_the_container_tasks_for_the_relay_and_its_probe(self):
        compose = yaml.safe_load((ROOT / "container/compose.local.yaml").read_text())
        tasks = compose["services"]["admin-ingress"]["pids_limit"]
        finished = threading.Event()

        def connect(*_arguments, **_options):
            outgoing, target = socket.socketpair()
            self.addCleanup(target.close)
            target.sendall(b"served")
            return outgoing

        def opened(server):
            client = socket.socket()
            self.addCleanup(client.close)
            client.settimeout(10)
            client.connect(server.server_address)
            return client, client.recv(1024) == b"served"

        output = StringIO()
        with (
            self.running_relay(finished) as (server, probe),
            redirect_stdout(output),
            patch("scripts.companion_relay.socket.create_connection", connect),
        ):
            # A rootless forwarder can deliver every published client over loopback.
            clients = [opened(server) for _ in range(tasks)]
            held = [client for client, served in clients if served]
            self.assertEqual(len(held), 8)
            # Relay process, probe process and its worker must all fit alongside the clients.
            self.assertLessEqual(len(held) + 3, tasks)
            self.assertEqual(
                json.loads(output.getvalue().splitlines()[0]),
                {"event": "admin_relay_failed", "errorType": "RelayFullError"},
            )
            self.assert_probe_served(probe)
            held[0].close()
            self.assertTrue(finished.wait(10), "The relay must end a closed connection")
            # Its slot is free before the thread ends, so one attempt decides.
            served = opened(server)[1]
            self.assertTrue(served, "A closed connection must make room for another one")

    def assert_probe_served(self, server):
        outgoing, target = socket.socketpair()
        with target, socket.socket() as probe, target.makefile("rb") as forwarded:
            self.addCleanup(outgoing.close)
            probe.settimeout(3)
            target.settimeout(3)
            with patch("scripts.companion_relay.socket.create_connection", return_value=outgoing):
                probe.connect(server.server_address)
                probe.sendall(b"GET /health HTTP/1.1\r\nHost: 127.0.0.1:8081\r\n\r\n")
                self.assertEqual(forwarded.readline(), b"GET /health HTTP/1.1\r\n")
            with socket.socket() as excess:
                excess.settimeout(3)
                excess.connect(server.server_address)
                self.assertEqual(excess.recv(1), b"", "Only one probe worker is reserved")
            target.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\nok")
            with HTTPResponse(probe) as response:
                response.begin()
                self.assertEqual((response.status, response.read()), (200, b"ok"))

    def test_an_idle_connection_does_not_delay_another_one(self):
        idle, held = socket.socketpair()
        outgoing, target = socket.socketpair()
        for stream in (idle, held, outgoing, target):
            self.addCleanup(stream.close)
        target.sendall(b"HTTP/1.0 200 OK\r\n\r\nhealthy")
        targets, opened = iter((idle, outgoing)), threading.Event()

        def connect(*_arguments, **_options):
            stream = next(targets)
            opened.set()
            return stream

        with (
            Server(("127.0.0.1", 0), Relay) as server,
            patch("scripts.companion_relay.socket.create_connection", connect),
            socket.socket() as waiting,
            socket.socket() as client,
        ):
            thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
            thread.start()
            self.addCleanup(thread.join, 10)
            self.addCleanup(server.shutdown)
            waiting.connect(server.server_address)
            self.assertTrue(opened.wait(10))
            client.settimeout(3)  # The limit of the declared health probe.
            client.connect(server.server_address)
            self.assertIn(b"200 OK", client.recv(1024))
