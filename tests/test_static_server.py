"""Public documentation hosting serves only its static tree and reveals no operational state."""

import io
import json
import threading
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from pathlib import Path
from socket import SOMAXCONN, create_connection, socket
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.static_server import create_server


class StaticServerBacklogTest(unittest.TestCase):
    def test_listener_admits_a_burst_before_accepting(self):
        listen = socket.listen

        def listen_with_platform_backlog(listener, backlog):
            # Fail before a blocking connect can stall on a full queue with accept held.
            self.assertEqual(backlog, SOMAXCONN)
            listen(listener, backlog)

        with TemporaryDirectory() as directory, ExitStack() as stack:
            site = Path(directory)
            (site / "index.html").write_text("Public documentation")
            with patch.object(socket, "listen", listen_with_platform_backlog):
                server = stack.enter_context(create_server(site, port=0))
            clients = [stack.enter_context(socket()) for _ in range(16)]
            # Complete the handshakes, but leave all clients queued for the first accept.
            for client in clients:
                client.connect(server.server_address)
            admitted = []
            for _ in clients:
                connection, peer = server.get_request()
                with connection:
                    admitted.append(peer)
            self.assertCountEqual(admitted, [client.getsockname() for client in clients])


class StaticServerTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        site = self.root / "site"
        site.mkdir()
        (site / "index.html").write_text("<h1>Public documentation</h1>")
        (site / "empty").mkdir()
        (self.root / "private.txt").write_text("PRIVATE-CANARY")
        (site / "escape.txt").symlink_to(self.root / "private.txt")
        self.server = create_server(site, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, path):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        self.addCleanup(connection.close)
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read().decode()

    def test_public_pages_and_health_work_without_an_account(self):
        status, headers, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn("Public documentation", body)
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        status, _, body = self.request("/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"status": "ok", "service": "documentation"})

    def test_traversal_symlinks_and_directory_listings_expose_no_private_content(self):
        for path in ("/../private.txt", "/escape.txt", "/empty/"):
            with self.subTest(path=path):
                status, _, body = self.request(path)
                self.assertEqual(status, 404)
                self.assertNotIn("PRIVATE-CANARY", body)

    def test_diagnostics_are_json_on_stdout_without_raw_paths_or_query_text(self):
        output = io.StringIO()
        with redirect_stdout(output):
            self.request("/absent?PRIVATE-CANARY")
        self.assertNotIn("PRIVATE-CANARY", output.getvalue())
        records = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(records[0]["status"], 404)
        self.assertEqual(records[0]["event"], "documentation_request")

    def test_malformed_request_logs_only_error_type_and_server_stays_healthy(self):
        output, errors = io.StringIO(), io.StringIO()
        # Send bytes directly: HTTPConnection itself parses absolute request targets.
        # An unmatched IPv6 bracket reaches urlsplit in the real request handler.
        with redirect_stdout(output), redirect_stderr(errors):
            with create_connection(("127.0.0.1", self.server.server_port), timeout=3) as connection:
                connection.sendall(
                    b"GET http://[PRIVATE-CANARY/private-path?secret=value HTTP/1.1\r\n"
                    b"Host: localhost\r\nConnection: close\r\n\r\n"
                )
                self.assertEqual(connection.recv(4096), b"")
            status, _, body = self.request("/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"status": "ok", "service": "documentation"})
        self.assertEqual(errors.getvalue(), "")
        self.assertEqual(
            [json.loads(line) for line in output.getvalue().splitlines()],
            [
                {"event": "documentation_request_failed", "errorType": "ValueError"},
                {"event": "documentation_request", "status": 200},
            ],
        )

    def test_missing_static_entry_page_fails_before_listening(self):
        with self.assertRaises(ValueError):
            create_server(self.root / "missing", port=0)

    def test_directory_index_symlink_cannot_escape_the_public_tree(self):
        index = self.root / "site/index.html"
        index.unlink()
        index.symlink_to(self.root / "private.txt")
        status, _, body = self.request("/")
        self.assertEqual(status, 404)
        self.assertNotIn("PRIVATE-CANARY", body)

    def test_dangling_external_index_is_rejected_before_falling_back_to_another_index(self):
        directory = self.root / "site/empty"
        (directory / "index.html").symlink_to(self.root / "not-yet-created")
        (directory / "index.htm").write_text("<h1>Fallback</h1>")
        status, _, body = self.request("/empty/")
        self.assertEqual(status, 404)
        self.assertNotIn("Fallback", body)

    def test_nested_htm_index_blocks_external_symlinks_but_serves_public_content(self):
        index = self.root / "site/empty/index.htm"
        index.symlink_to(self.root / "private.txt")
        status, _, body = self.request("/empty/")
        self.assertEqual(status, 404)
        self.assertNotIn("PRIVATE-CANARY", body)
        index.unlink()
        index.write_text("<h1>Nested public guide</h1>")
        status, _, body = self.request("/empty/")
        self.assertEqual(status, 200)
        self.assertIn("Nested public guide", body)
