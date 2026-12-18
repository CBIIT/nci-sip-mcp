"""Original evidence inventories are captured before a validation job runs."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import operator_inventory
from scripts.benchmark_report import fingerprint_value


class OperatorInventoryTest(unittest.TestCase):
    def test_collection_failure_preserves_exit_status_without_publishing_snapshots(self):
        with TemporaryDirectory() as temporary:
            output = Path(temporary) / "original"
            argv = ["operator_inventory", "--output", str(output), "--kind", "acceptance"]
            with (
                patch.object(sys, "argv", argv),
                patch.object(operator_inventory, "collect", return_value=2),
            ):
                self.assertEqual(operator_inventory.main(), 2)
            self.assertFalse(output.exists())

    def snapshots(self, directory, kind):
        result = subprocess.run(  # noqa: S603 - fixed inventory collector, no server execution
            [
                sys.executable,
                "-m",
                "scripts.operator_inventory",
                "--output",
                str(directory),
                "--kind",
                kind,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return {
            name: json.loads((directory / f"{name}.json").read_text())
            for name in ("catalogue", "stories", "expectations", "selection")
        }

    def test_acceptance_snapshots_cover_original_cases_and_their_story_and_gate_attribution(self):
        with TemporaryDirectory() as temporary:
            snapshots = self.snapshots(Path(temporary), "acceptance")
        cases = snapshots["catalogue"]["cases"]
        self.assertGreater(len(cases), 0)
        self.assertEqual(set(cases), set(snapshots["selection"]))
        self.assertEqual(set(cases), set(snapshots["stories"]))
        self.assertEqual(set(cases), set(snapshots["expectations"]))
        self.assertTrue(any(row["gate"] for row in cases.values()))
        self.assertTrue(any(row["tool"] == "get_concept" for row in cases.values()))

    def test_benchmark_selection_binds_fixture_mode_and_fixed_calls(self):
        with TemporaryDirectory() as temporary:
            snapshots = self.snapshots(Path(temporary), "benchmark")
        selection = snapshots["selection"]
        self.assertEqual(
            [case["tool"] for case in selection["cases"]],
            [
                "get_concept",
                "search_concepts",
                "get_data_element",
                "get_form",
                "match_data_elements",
                "find_data_elements_for_concept",
                "ground_value",
                "expand_cohort",
                "harmonize_data_dictionary",
            ],
        )
        self.assertEqual(
            selection["fingerprint"]["workload"], fingerprint_value(selection["cases"])
        )
        self.assertEqual(
            selection["fingerprint"]["transport"], fingerprint_value("streamable-http")
        )
        self.assertEqual(selection["fingerprint"]["mode"], fingerprint_value("fixture"))
        self.assertIsNone(selection["fingerprint"]["release"])
