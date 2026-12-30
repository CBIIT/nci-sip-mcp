"""Configuration evidence names its actual target and excludes unapproved settings."""

import json
import os
import signal
import socket
import subprocess
import sys
import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fakes import child_announcement
from nci_sip_mcp.config import PRODUCTION_BASE_URLS, Settings
from nci_sip_mcp.config_snapshot import capture, serving_snapshot


class ConfigurationSnapshotTest(unittest.TestCase):
    def test_only_explicit_safe_fields_leave_the_selected_target(self):
        settings = Settings(
            cadsr_credential="PRIVATE:CREDENTIAL",
            evs_license_key="PRIVATE-LICENCE",
            data_dir=Path("PRIVATE-PATH"),
            embedding_model="PRIVATE-MODEL",
            embedding_provider="sentence-transformers",
            timeout_seconds=17,
        )
        snapshot = capture(settings, {"NCI_SIP_TIMEOUT_SECONDS"}, cli_transport=True)
        raw = json.dumps(snapshot)
        self.assertNotIn("PRIVATE", raw)
        self.assertNotIn("credential", raw)
        self.assertNotIn("http_auth", raw)
        self.assertEqual(
            snapshot["settings"]["timeout_seconds"], {"value": 17.0, "origin": "environment"}
        )
        self.assertEqual(snapshot["settings"]["transport"]["origin"], "cli")
        self.assertEqual(snapshot["settings"]["profile"]["origin"], "default")

    def test_capture_does_not_infer_values_from_the_companion_environment(self):
        with patch.dict(os.environ, {"NCI_SIP_TIMEOUT_SECONDS": "91"}):
            snapshot = capture(Settings(timeout_seconds=12), set())
        self.assertEqual(snapshot["settings"]["timeout_seconds"]["value"], 12.0)
        self.assertEqual(snapshot["settings"]["transport"]["origin"], "default")

    def test_separate_captures_name_distinct_target_instances(self):
        first = capture(Settings(), set())
        second = capture(Settings(), set())
        self.assertNotEqual(first["instance"], second["instance"])

    def test_serving_snapshot_uses_exclusive_creation_and_removes_its_own_record(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "target.json"
            with serving_snapshot(path, Settings(), set()) as snapshot:
                self.assertEqual(json.loads(path.read_bytes()), snapshot)
                self.assertEqual(snapshot["settings"]["transport"]["origin"], "default")
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                with self.assertRaises(FileExistsError), serving_snapshot(path, Settings(), set()):
                    self.fail("A second target must not overwrite the first")
            self.assertFalse(path.exists())

    def test_a_server_ended_by_sigterm_leaves_the_path_free_for_the_next_start(self):
        command = [sys.executable, "-m", "nci_sip_mcp.cli", "serve", "--configuration-snapshot"]
        with TemporaryDirectory() as temporary, socket.create_server(("127.0.0.1", 0)) as listener:
            path, port = Path(temporary) / "target.json", listener.getsockname()[1]
            environment = os.environ | {
                "NCI_SIP_DATA_DIR": str(Path(temporary) / "data"),
                "NCI_SIP_TRANSPORT": "streamable-http",
                "NCI_SIP_HTTP_PORT": str(port),
                "NCI_SIP_HTTP_FD": str(listener.fileno()),
            }
            with subprocess.Popen(  # noqa: S603 - this interpreter and fixed arguments
                [*command, str(path)],
                env=environment,
                pass_fds=(listener.fileno(),),
                stderr=subprocess.DEVNULL,
            ) as child:
                try:
                    # The listener is open already, so the request waits for the server.
                    with closing(HTTPConnection("127.0.0.1", port, timeout=60)) as connection:
                        connection.request("GET", "/health")
                        self.assertEqual(connection.getresponse().status, 200)
                    self.assertTrue(path.exists())
                    child.send_signal(signal.SIGTERM)
                    self.assertEqual(child.wait(timeout=60), -signal.SIGTERM)
                finally:
                    child.kill()
            self.assertFalse(path.exists())

    def test_a_stdio_server_that_ignores_sigterm_keeps_serving_and_keeps_its_snapshot(self):
        # As a server started by a parent that ignores SIGTERM: the child inherits that.
        ignoring = (
            "import signal, sys; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "from nci_sip_mcp.cli import main; sys.exit(main())"
        )
        serve = ["serve", "--transport", "stdio", "--configuration-snapshot"]
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "target.json"
            command = [sys.executable, "-c", ignoring, *serve, str(path)]
            environment = os.environ | {"NCI_SIP_DATA_DIR": str(Path(temporary) / "data")}
            stderr = Path(temporary) / "stderr"
            with (
                stderr.open("wb") as errors,
                subprocess.Popen(  # noqa: S603 - this interpreter and fixed arguments
                    command,
                    env=environment,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=errors,
                ) as child,
            ):

                def ping(number):
                    request = {"jsonrpc": "2.0", "id": number, "method": "ping"}
                    child.stdin.write(json.dumps(request).encode() + b"\n")
                    child.stdin.flush()
                    reply = child_announcement(child, stderr, expected=f"ping {number} reply")
                    return json.loads(reply)["id"]

                try:
                    self.assertEqual(ping(1), 1)
                    published = path.read_bytes()
                    child.send_signal(signal.SIGTERM)
                    self.assertEqual(ping(2), 2)
                    self.assertTrue(path.exists())
                    self.assertEqual(path.read_bytes(), published)
                    child.stdin.close()
                    self.assertEqual(child.wait(timeout=60), 0)
                finally:
                    child.kill()
            self.assertFalse(path.exists())

    def test_as_pid_1_the_default_disposition_stays_because_the_kernel_drops_the_signal(self):
        previous = signal.signal(signal.SIGTERM, signal.SIG_DFL)
        self.addCleanup(signal.signal, signal.SIGTERM, previous)
        with TemporaryDirectory() as temporary, patch("os.getpid", return_value=1):
            path = Path(temporary) / "target.json"
            with serving_snapshot(path, Settings(), set()):
                self.assertIs(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)
                self.assertTrue(path.exists())
            self.assertFalse(path.exists())

    def test_shutdown_preserves_a_replacement_snapshot(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "target.json"
            with serving_snapshot(path, Settings(), set()):
                replacement = capture(Settings(timeout_seconds=22), set())
                path.write_text(json.dumps(replacement))
            self.assertEqual(json.loads(path.read_bytes()), replacement)

    def test_failed_atomic_publication_leaves_no_partial_snapshot_or_scratch(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "target.json"
            with (
                patch("nci_sip_mcp.config_snapshot.os.link", side_effect=OSError("full")),
                self.assertRaises(OSError),
                serving_snapshot(path, Settings(), set()),
            ):
                self.fail("Serving must not start after snapshot publication failure")
            self.assertEqual(list(Path(temporary).iterdir()), [])

    def test_fixture_snapshot_requires_no_endpoint_disclosure(self):
        settings = Settings(
            upstream_mode="fixture",
            **dict.fromkeys(PRODUCTION_BASE_URLS, "https://PRIVATE.example"),
        )
        snapshot = capture(settings, {"NCI_SIP_UPSTREAM_MODE"})
        self.assertEqual(snapshot["settings"]["upstream_mode"]["value"], "fixture")
        self.assertNotIn("PRIVATE", json.dumps(snapshot))

    def test_external_removal_and_symlink_replacement_do_not_delete_other_files(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "target.json"
            with serving_snapshot(path, Settings(), set()):
                path.unlink()
            self.assertFalse(path.exists())
            other = Path(temporary) / "other.json"
            with serving_snapshot(path, Settings(), set()):
                other.write_bytes(path.read_bytes())
                path.unlink()
                path.symlink_to(other)
            self.assertTrue(path.is_symlink())
            self.assertTrue(other.exists())
