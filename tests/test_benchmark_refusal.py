"""Benchmark CLI refusal is observable before any live resource or report acquisition."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import benchmark

PROGRAM = """
import os, runpy, socket, ssl, subprocess, sys
from pathlib import Path
from nci_sip_acceptance import client, environments
marker = Path(sys.argv[1])
sys.argv = ['benchmark', *sys.argv[2:]]
for key in list(os.environ):
    if key.startswith(('NCI_SIP_', 'NCI_SI_')) or environments.external_runtime_setting(key):
        os.environ.pop(key)
if sys.argv[sys.argv.index('--mode') + 1] == 'live':
    os.environ['NCI_SIP_ACCEPTANCE_ENVIRONMENT'] = 'evs-only'
    def acquired(*args, **kwargs):
        marker.write_text('resource acquired')
        raise RuntimeError('live preflight acquired a process or socket')
    subprocess.Popen = socket.socket = acquired
runpy.run_module('scripts.benchmark', run_name='__main__')
"""


class BenchmarkRefusalTest(unittest.TestCase):
    def test_live_multisession_cli_refuses_but_fixture_cli_keeps_its_measurements(self):
        for mode in ("fixture", "live"):
            with self.subTest(mode=mode), TemporaryDirectory() as directory:
                output = Path(directory) / "report.json"
                marker = Path(directory) / "acquired"
                original = b"preserved prior report"
                output.write_bytes(original)
                result = subprocess.run(  # noqa: S603 - fixed real CLI in an owned child.
                    [
                        sys.executable,
                        "-c",
                        PROGRAM,
                        str(marker),
                        "--mode",
                        mode,
                        "--case",
                        "match_data_elements",
                        "--repetitions",
                        "1",
                        "--output",
                        str(output),
                    ],
                    cwd=benchmark.ROOT,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertFalse(marker.exists(), result.stderr)
                if mode == "live":
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn("multiple live benchmark sessions", result.stderr)
                    self.assertIn("#480", result.stderr)
                    self.assertEqual(output.read_bytes(), original)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    report = json.loads(output.read_text())
                    self.assertIs(report["complete"], True)
                    self.assertEqual(report["mode"], "fixture")
                    self.assertEqual(
                        [row["tool"] for row in report["cases"]], ["match_data_elements"]
                    )
