"""Clean baseline timing evidence keeps exact caller node IDs with or without xdist."""

import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pytest import ExitCode, TestReport
from scripts.validation.mutation_baseline import Timings

ROOT = Path(__file__).resolve().parents[1]


class MutationBaselineTest(unittest.TestCase):
    def run_baseline(self, source, workers):
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (scratch / "test_roster.py").write_text(source)
        output = scratch / "roster.json"
        environment = {**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_ADDOPTS": ""}
        command = [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "scripts.validation.mutation_baseline",
            "--mutmut-roster",
            str(output),
            "-n",
            str(workers),
            "-q",
        ]
        result = subprocess.run(  # noqa: S603 - fixed CLI and isolated test source
            command,
            cwd=scratch,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        return result, output

    def test_completed_parameterized_calls_keep_exact_ids_and_skips_stay_out(self):
        source = (
            "import pytest\n"
            "@pytest.mark.parametrize('value', [1, 2], ids=['first', 'second'])\n"
            "def test_pass(value):\n"
            "    assert value > 0\n"
            "@pytest.mark.skip(reason='fixture')\n"
            "def test_skip():\n"
            "    raise AssertionError\n"
        )
        for workers in (0, 2):
            with self.subTest(workers=workers):
                result, output = self.run_baseline(source, workers)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                durations = json.loads(output.read_text())
                self.assertEqual(
                    set(durations),
                    {
                        "test_roster.py::test_pass[first]",
                        "test_roster.py::test_pass[second]",
                    },
                )
                self.assertTrue(
                    all(math.isfinite(value) and value >= 0 for value in durations.values())
                )

    def test_failed_clean_baseline_does_not_publish_a_partial_roster(self):
        source = "def test_ok():\n    assert True\n\ndef test_failure():\n    assert False\n"
        result, output = self.run_baseline(source, 0)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("test_roster.py::test_failure", result.stdout)
        self.assertFalse(output.exists())

    def test_seeded_duration_matches_mutmut_test_call_timing_basis(self):
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        output = scratch / "timings.roster"
        listener = Timings(output)
        node = "tests/test_fixture.py::test_value"
        for phase, duration in (("setup", 9.0), ("call", 0.25), ("teardown", 8.0)):
            listener.pytest_runtest_logreport(
                TestReport(
                    node,
                    ("tests/test_fixture.py", 1, "test_value"),
                    {},
                    "passed",
                    None,
                    phase,
                    duration=duration,
                )
            )
        listener.pytest_sessionfinish(ExitCode.OK)
        self.assertEqual(json.loads(output.read_text()), {node: 0.25})
