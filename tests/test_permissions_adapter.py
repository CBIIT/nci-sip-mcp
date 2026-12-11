"""The secured fixture adapter owns the endpoint it publishes to its harness."""

import json
import stat
import subprocess
import sys
import time
import unittest
from contextlib import contextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx2

from nci_sip_acceptance.client import server_environment

ROOT = Path(__file__).resolve().parents[1]
# A cold interpreter and HTTP initialization need room under four-worker contention.
# Re-measure startup in the required repetition sample before reducing this deadline.
START_SECONDS = 15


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
                    child.wait(timeout=min(0.05, remaining))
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
            refused = httpx2.post(base + "/mcp", json={}, timeout=START_SECONDS)
            self.assertEqual(refused.status_code, 401)
            self.assertEqual(refused.headers["cache-control"], "no-store")
            metadata_url = base + "/.well-known/oauth-protected-resource/mcp"
            self.assertIn(
                f'resource_metadata="{metadata_url}"', refused.headers["www-authenticate"]
            )
            metadata = httpx2.get(metadata_url, timeout=START_SECONDS)
            self.assertEqual(metadata.status_code, 200)
            self.assertEqual(metadata.json()["resource"], base + "/mcp")
