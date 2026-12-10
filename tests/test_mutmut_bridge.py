"""The native coverage handoff uses exactly the installed Mutmut stats format."""

import json
import tempfile
from contextlib import chdir
from pathlib import Path
from unittest import TestCase

from mutmut import configuration, stats
from mutmut.state import reset_state, state
from scripts.validation.mutmut_bridge import pool_routes, write_stats

FIRST = "tests/test_demo.py::test_first"
SECOND = "tests/test_demo.py::test_second"
OUTSIDE_POOL = "tests/test_other.py::test_removed"
FUNCTION = "demo.x_answer"


class MutmutBridgeTest(TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(directory))
        self.addCleanup(configuration.reset_config)
        self.addCleanup(reset_state)
        configuration.reset_config()
        reset_state()
        Path("src").mkdir()
        Path("pyproject.toml").write_text('[tool.mutmut]\nsource_paths = ["src"]\n')

    def test_installed_stats_format_preserves_coverage_selected_tests_and_baseline_roster(self):
        durations = {FIRST: 0.25, SECOND: 1.5}
        path = write_stats({FUNCTION: {SECOND, OUTSIDE_POOL}}, durations)
        self.assertEqual(path, Path("mutants/mutmut-stats.json"))
        self.assertEqual(
            json.loads(path.read_text()),
            {
                "tests_by_mangled_function_name": {FUNCTION: [SECOND]},
                "duration_by_test": durations,
                "stats_time": None,
                "function_hashes": {},
                "function_dependencies": {},
                "config_fingerprint": configuration.config().config_fingerprint(),
                "watched_file_hashes": {},
                "git_commit": None,
                "test_file_hashes": {},
            },
        )
        reset_state()
        self.assertTrue(stats.load_stats())
        self.assertEqual(state().tests_by_mangled_function_name, {FUNCTION: {SECOND}})
        self.assertEqual(state().duration_by_test, durations)

    def test_bridge_refuses_to_overwrite_an_existing_stats_file(self):
        path = Path("mutants/mutmut-stats.json")
        path.parent.mkdir()
        path.write_text("existing stats")

        with self.assertRaisesRegex(ValueError, "fresh Mutmut directory"):
            write_stats({FUNCTION: {FIRST}}, {FIRST: 0.25})

        self.assertEqual(path.read_text(), "existing stats")

    def test_only_calls_inside_the_function_and_selected_pool_establish_unit_selection(self):
        file = Path("src/demo.py")
        file.write_text("def answer():\n    return 17\n\ndef unused():\n    return 13\n")
        routes = pool_routes(
            Path.cwd(),
            Path("."),
            "unit",
            {str(file): {"1": [""], "2": [FIRST + "|run", OUTSIDE_POOL + "|run"], "4": [""]}},
            [(str(file), "answer"), (str(file), "unused")],
            {FIRST, SECOND},
        )

        self.assertEqual(routes, {FUNCTION: {FIRST}, "demo.x_unused": set()})

    def test_fixture_pool_runs_when_a_shared_server_cannot_name_the_calling_test(self):
        file = Path("src/demo.py")
        file.write_text("class Tool:\n    async def answer(self):\n        return 17\n")
        pool = {"acceptance/" + FIRST, "acceptance/" + SECOND}
        routes = pool_routes(
            Path.cwd(),
            Path("."),
            "fixture",
            {str(file): {"3": [OUTSIDE_POOL + "|setup"]}},
            [(str(file), "Tool.answer")],
            pool,
        )

        self.assertEqual(routes, {"demo.xǁToolǁanswer": pool})
