"""An addition without a detected licence fails the licence job."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GRAPH = Path(__file__).with_name("fixtures") / "advisories/licence-graph.json"
CLEAN = {"unlicensed": [], "unresolved": [], "forbidden": []}


class DependencyLicenceTest(unittest.TestCase):
    def setUp(self):
        self.graph = json.loads(GRAPH.read_text())

    def report(self, changes, invalid):
        # The job runs the module with the runner's Python, without the project installed.
        return subprocess.run(
            [sys.executable, "-S", "-m", "scripts.dependency_licence"],
            cwd=ROOT,
            env={
                **os.environ,
                "PYTHONPATH": "",
                "BASE": "a" * 40,
                "HEAD": "b" * 40,
                "CHANGES": json.dumps(changes),
                "INVALID": json.dumps(invalid),
            },
            capture_output=True,
            text=True,
            check=False,
        )

    def test_licensed_changes_pass_and_are_logged(self):
        result = self.report(self.graph[1:], CLEAN)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        first, *rows = result.stdout.splitlines()
        self.assertEqual(first, f"Reviewed 2 graph changes from {'a' * 40} to {'b' * 40}")
        self.assertEqual(
            json.loads(rows[0]),
            {
                "change_type": "added",
                "manifest": "src/nci_sip_mcp/server-requirements.txt",
                "package_url": "pkg:pypi/pathspec@1.1.1",
                "license": "MPL-2.0",
            },
        )

    def test_no_package_is_exempt_from_a_detected_licence(self):
        result = self.report(self.graph, CLEAN | {"unlicensed": [self.graph[0]]})
        self.assertEqual(result.returncode, 1)
        self.assertIn("pkg:pypi/terminology-semantic-index", result.stdout)
        self.assertIn("did not establish a licence", result.stderr)

    def test_unverifiable_action_outputs_are_refused(self):
        for changes, invalid, diagnostic in (
            (["invalid"], CLEAN, "Expected one graph change array"),
            ([], {}, "did not establish a licence"),
            (self.graph, CLEAN | {"unresolved": [self.graph[0]]}, "forbidden or unresolved"),
            (self.graph, CLEAN | {"forbidden": [self.graph[0]]}, "forbidden or unresolved"),
        ):
            with self.subTest(diagnostic=diagnostic):
                result = self.report(changes, invalid)
                self.assertEqual(result.returncode, 1)
                self.assertIn(diagnostic, result.stderr)


if __name__ == "__main__":
    unittest.main()
