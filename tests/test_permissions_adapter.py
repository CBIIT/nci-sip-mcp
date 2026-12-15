"""The secured fixture adapter owns the endpoint it publishes to its harness."""

import errno
import json
import os
import stat
import subprocess
import sys
import time
import unittest
from contextlib import contextmanager, redirect_stderr, suppress
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx2
from scripts import permissions_fixture

from nci_sip_acceptance.client import server_environment
from nci_sip_acceptance.secured_adapter import PUBLICATION_CHECK_SECONDS, START_SECONDS

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def adapter(directory):
    authority = directory / "authority.json"
    authority.write_text(json.dumps({"tokens": {}, "policies": {}}))
    endpoint = directory / "endpoint"
    environment = server_environment("fixture", directory / "data", "http://127.0.0.1:9") | {
        "NCI_SIP_TEST_AUTHORITY_FILE": str(authority),
        "NCI_SIP_TEST_HTTP_ENDPOINT_FILE": str(endpoint),
    }
    with (directory / "adapter.log").open("w") as log:
        child = subprocess.Popen(  # noqa: S603 - the repository's own adapter and interpreter.
            [sys.executable, str(ROOT / "scripts/permissions_fixture.py")],
            env=environment,
            stdout=log,
            stderr=log,
        )
        try:
            deadline = time.monotonic() + START_SECONDS
            while not endpoint.exists() and child.poll() is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                # Wait for publication or child exit, bounded by the startup budget.
                with suppress(subprocess.TimeoutExpired):
                    child.wait(timeout=min(PUBLICATION_CHECK_SECONDS, remaining))
            yield endpoint
        finally:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)


class AdapterEndpointTest(unittest.TestCase):
    def test_published_private_port_serves_its_own_authentication_audience(self):
        """Given no reserved port, the published listener and advertised audience agree."""
        with TemporaryDirectory() as temporary, adapter(Path(temporary)) as endpoint:
            self.assertTrue(endpoint.is_file(), "adapter did not publish its owned port")
            published = endpoint.read_text(encoding="ascii")
            self.assertRegex(published, r"\A[0-9]+\Z")
            port = int(published)
            self.assertGreaterEqual(port, 1)
            self.assertLessEqual(port, 65535)
            self.assertEqual(stat.S_IMODE(endpoint.stat().st_mode), 0o600)
            base = f"http://127.0.0.1:{port}"
            refused = httpx2.post(base + "/mcp", json={}, timeout=START_SECONDS, trust_env=False)
            self.assertEqual(refused.status_code, 401)
            self.assertEqual(refused.headers["cache-control"], "no-store")
            metadata_url = base + "/.well-known/oauth-protected-resource/mcp"
            self.assertIn(
                f'resource_metadata="{metadata_url}"', refused.headers["www-authenticate"]
            )
            metadata = httpx2.get(metadata_url, timeout=START_SECONDS, trust_env=False)
            self.assertEqual(metadata.status_code, 200)
            self.assertEqual(metadata.json()["resource"], base + "/mcp")

    def test_replacement_leaves_an_open_reader_on_the_previous_complete_record(self):
        """Atomic publication changes the directory entry, never a record already held."""
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "endpoint"
            path.write_text("12345")
            with path.open() as previous:
                permissions_fixture.publish_port(path, 54321)
                self.assertEqual(previous.read(), "12345")
            self.assertEqual(path.read_text(), "54321")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["endpoint"])

    def test_unpublishable_endpoint_refuses_before_serving_and_removes_temporary_file(self):
        """A directory at the destination cannot become a port record or a served endpoint."""
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            publication = directory / "publication"
            endpoint = publication / "endpoint"
            endpoint.mkdir(parents=True)
            environment = server_environment("fixture", directory / "data", "http://127.0.0.1:9")
            environment |= {
                "NCI_SIP_TEST_HTTP_ENDPOINT_FILE": str(endpoint),
                "NCI_SIP_TEST_AUTHORITY_FILE": str(directory / "authority.json"),
            }
            stderr = StringIO()
            with (
                patch.dict(os.environ, environment, clear=True),
                patch.dict(sys.modules, {"permissions_fixture": permissions_fixture}),
                redirect_stderr(stderr),
                patch.object(
                    permissions_fixture.uvicorn.Server,
                    "main_loop",
                    side_effect=AssertionError("served before successful port publication"),
                ),
                self.assertRaises(SystemExit) as refused,
            ):
                permissions_fixture.main()
            self.assertEqual(refused.exception.code, 3)
            (failure,) = (
                stage
                for line in stderr.getvalue().splitlines()
                if line.startswith('{"secured_fixture_startup": ')
                and (stage := json.loads(line)).get("errno") is not None
            )
            self.assertEqual(failure["secured_fixture_startup"], "publish-error")
            self.assertEqual(failure["errno"], errno.EISDIR)
            self.assertEqual(list(endpoint.iterdir()), [])
            self.assertEqual(sorted(p.name for p in publication.iterdir()), ["endpoint"])
