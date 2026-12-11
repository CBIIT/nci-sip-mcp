"""The cutover verdict distinguishes raw timeouts and evidence errors from kills."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class MutmutVerdictTest(unittest.TestCase):
    def report(self, exits, *scope):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        meta = Path(scratch) / "module.py.meta"
        meta.write_text(json.dumps({"exit_code_by_key": exits}))
        return subprocess.run(  # noqa: S603 - fixed CLI and test-owned metadata
            [sys.executable, "-m", "scripts.validation.mutmut_verdict", str(meta), *scope],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_timeout_blocks_in_a_changed_file_even_outside_a_touched_function(self):
        exits = {"module.x_new__mutmut_1": 1, "module.x_old__mutmut_1": 36}
        result = self.report(exits, "--changed-file", "--touched", "module.x_new")
        self.assertEqual(
            (result.returncode, result.stderr, json.loads(result.stdout)),
            (
                1,
                "",
                [
                    {
                        "key": "module.x_new__mutmut_1",
                        "exit_code": 1,
                        "outcome": "KILLED",
                        "blocking": False,
                    },
                    {
                        "key": "module.x_old__mutmut_1",
                        "exit_code": 36,
                        "outcome": "TIMEOUT",
                        "blocking": True,
                    },
                ],
            ),
        )

    def test_old_timeouts_are_reported_and_do_not_block(self):
        timeout_codes = (-24, 24, 36, 152, 255)
        exits = {f"module.x_old__mutmut_{i}": code for i, code in enumerate(timeout_codes, 1)}
        result = self.report(exits)
        expected = [
            {"key": key, "exit_code": code, "outcome": "TIMEOUT", "blocking": False}
            for key, code in exits.items()
        ]
        self.assertEqual(
            (result.returncode, result.stderr, json.loads(result.stdout)), (0, "", expected)
        )

    def test_touched_surviving_and_untested_mutants_block_but_other_survivors_do_not(self):
        exits = {
            "module.x_changed__mutmut_1": 0,
            "module.x_changed__mutmut_2": 33,
            "module.x_old__mutmut_1": 0,
        }
        result = self.report(exits, "--changed-file", "--touched", "module.x_changed")
        self.assertEqual(
            (result.returncode, result.stderr, json.loads(result.stdout)),
            (
                1,
                "",
                [
                    {
                        "key": "module.x_changed__mutmut_1",
                        "exit_code": 0,
                        "outcome": "SURVIVED",
                        "blocking": True,
                    },
                    {
                        "key": "module.x_changed__mutmut_2",
                        "exit_code": 33,
                        "outcome": "NO_TESTS",
                        "blocking": True,
                    },
                    {
                        "key": "module.x_old__mutmut_1",
                        "exit_code": 0,
                        "outcome": "SURVIVED",
                        "blocking": False,
                    },
                ],
            ),
        )

    def test_pytest_internal_error_and_missing_exit_block_as_infrastructure(self):
        exits = {"module.x_first__mutmut_1": 3, "module.x_second__mutmut_1": None}
        result = self.report(exits)
        self.assertEqual(
            (result.returncode, result.stderr, json.loads(result.stdout)),
            (
                1,
                "",
                [
                    {
                        "key": "module.x_first__mutmut_1",
                        "exit_code": 3,
                        "outcome": "INFRA",
                        "blocking": True,
                    },
                    {
                        "key": "module.x_second__mutmut_1",
                        "exit_code": None,
                        "outcome": "INFRA",
                        "blocking": True,
                    },
                ],
            ),
        )

    def test_boolean_exit_is_invalid_evidence_rather_than_a_kill(self):
        result = self.report({"module.x_new__mutmut_1": True})
        self.assertEqual((result.returncode, result.stdout), (2, ""))
        self.assertIn("Invalid raw exit code for module.x_new__mutmut_1", result.stderr)
