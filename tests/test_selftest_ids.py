"""Frozen mutation selections remain usable when an installation's version changes."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NODE = "selftests/test_request_metadata.py::test_metadata_family_refuses_changed_request_fields"
COLLECT = """import json, sys
from pathlib import Path
import pytest
import nci_sip_mcp

class Record:
    def pytest_collection_finish(self, session):
        Path(sys.argv[2]).write_text(json.dumps({
            'version': nci_sip_mcp.__version__,
            'nodes': [item.nodeid for item in session.items],
        }))

raise SystemExit(pytest.main([
    '-c', sys.argv[1] + '/acceptance/pyproject.toml',
    sys.argv[1] + '/acceptance/' + sys.argv[3],
    '--collect-only', '-q', '-p', 'no:cacheprovider', '-o', 'addopts=',
], plugins=[Record()]))
"""


class SelftestIdsTest(unittest.TestCase):
    def test_metadata_refusal_ids_survive_installed_version_change(self):
        expected = [
            f"{NODE}[{case}]"
            for case in (
                "extra-query",
                "empty-query",
                "child-path",
                "wrong-accept",
                "extra-header",
                "empty-correlation",
                "invalid-correlation",
                "wrong-host",
                "body",
                "wrong-user-agent",
            )
        ]
        observed = []
        with tempfile.TemporaryDirectory() as directory:
            for version in ("0.49.6.dev8+g314a15d", "0.49.7.dev4+g314a15d"):
                installed = Path(directory) / version
                metadata = installed / f"nci_sip_mcp-{version}.dist-info"
                metadata.mkdir(parents=True)
                (metadata / "METADATA").write_text(
                    f"Metadata-Version: 2.4\nName: nci-sip-mcp\nVersion: {version}\n"
                )
                report = installed / "collected.json"
                environment = dict(os.environ)
                environment.pop("SELFTEST_SHARD", None)
                environment["PYTEST_ADDOPTS"] = ""
                result = subprocess.run(  # noqa: S603 - fixed local collection program and paths.
                    [sys.executable, "-c", COLLECT, str(ROOT), str(report), NODE],
                    cwd=installed,
                    env=environment,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                collected = json.loads(report.read_text())
                self.assertEqual(collected["version"], version)
                observed.append(collected["nodes"])
        self.assertEqual(observed, [expected, expected])
