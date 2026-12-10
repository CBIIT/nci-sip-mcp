"""The native coverage handoff uses exactly the installed Mutmut stats format."""

import json
import tempfile
from contextlib import chdir
from io import StringIO
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from mutmut import configuration, stats
from mutmut.state import reset_state, state
from scripts.validation.mutmut_bridge import main, pool_routes, write_stats

FIRST = "tests/test_demo.py::test_first"
SECOND = "tests/test_demo.py::test_second"
OUTSIDE_POOL = "tests/test_other.py::test_removed"
FUNCTION = "demo.x_answer"
TREE = {"sha": "a" * 40, "inputs": "b" * 64}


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
        # A caller may prepare an empty output directory. The stats belong only to this run.
        Path("mutants").mkdir()
        state().duration_by_test[OUTSIDE_POOL] = 9.0
        state().tests_by_mangled_function_name["old.x_answer"] = {OUTSIDE_POOL}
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

    def test_stats_refuse_empty_or_invalid_baseline_durations(self):
        for durations in ({}, {FIRST: -0.25}, {FIRST: float("inf")}, {FIRST: float("nan")}):
            with self.subTest(durations=durations):
                with self.assertRaisesRegex(ValueError, "finite nonnegative durations"):
                    write_stats({FUNCTION: {FIRST}}, durations)
                self.assertFalse(Path("mutants/mutmut-stats.json").exists())

    def test_selftest_routes_use_nested_package_node_ids_and_only_selected_calls(self):
        file = Path("acceptance/src/demo.py")
        file.parent.mkdir(parents=True)
        file.write_text("def answer():\n    return 17\n\ndef unused():\n    return 13\n")
        first = FIRST.replace("tests/", "selftests/")
        second = SECOND.replace("tests/", "selftests/")
        outside = OUTSIDE_POOL.replace("tests/", "selftests/")
        routes = pool_routes(
            Path.cwd(),
            Path("acceptance"),
            "selftest",
            {str(file): {"1": [""], "2": [first + "|run", outside + "|run"], "4": [""]}},
            [(str(file), "answer"), (str(file), "unused")],
            {first, second},
        )

        self.assertEqual(routes, {FUNCTION: {first}, "demo.x_unused": set()})

    def test_fixture_pool_runs_when_a_shared_server_cannot_name_the_calling_test(self):
        file = Path("src/demo.py")
        file.write_text("class Tool:\n    async def answer(self):\n        return 17\n")
        pool = {"acceptance/" + FIRST, "acceptance/" + SECOND}
        routes = pool_routes(
            Path.cwd(),
            Path("."),
            "fixture",
            {str(file): {"3": [OUTSIDE_POOL + "|run"]}},
            [(str(file), "Tool.answer")],
            pool,
        )

        self.assertEqual(routes, {"demo.xǁToolǁanswer": pool})

    def test_a_static_unit_context_uses_the_pool_when_no_calling_test_is_known(self):
        file = Path("src/demo.py")
        file.write_text("def answer():\n    return 17\n")
        routes = pool_routes(
            Path.cwd(),
            Path("."),
            "unit",
            {str(file): {"2": [OUTSIDE_POOL + "|setup"]}},
            [(str(file), "answer")],
            {FIRST, SECOND},
        )

        self.assertEqual(routes, {FUNCTION: {FIRST, SECOND}})

    def bridge_arguments(self):
        """Prepare two selected calls in distinct unit shards and two unrelated shards."""
        source = Path("src/demo.py")
        source.write_text("def answer():\n    return 17\n")
        durations = Path("durations.json")
        durations.write_text(json.dumps({FIRST: 0.25, SECOND: 1.5}))
        args = [
            "mutmut_bridge",
            "--root",
            ".",
            "--package",
            ".",
            "--domain",
            "unit",
            "--durations",
            str(durations),
            "--function",
            str(source),
            "answer",
        ]
        for shard, (file, node) in enumerate(
            [
                (str(source), FIRST),
                ("src/other.py", OUTSIDE_POOL),
                ("src/other.py", OUTSIDE_POOL),
                (str(source), SECOND),
            ],
            start=1,
        ):
            path = Path(f"unit-{shard}.json")
            path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        **TREE,
                        "domain": "unit",
                        "shard": f"{shard}/4",
                        "mapping": {file: {"2": [node + "|run"]}},
                    }
                )
            )
            args.extend(("--coverage", str(path)))
        return args

    @patch("scripts.validation.mutmut_bridge.identity", return_value=TREE)
    def test_cli_writes_readable_stats_from_all_coverage_shards(self, _):
        with (
            patch("sys.argv", self.bridge_arguments()),
            patch("sys.stdout", new_callable=StringIO) as output,
        ):
            main()

        self.assertEqual(output.getvalue(), "mutants/mutmut-stats.json\n")
        reset_state()
        self.assertTrue(stats.load_stats())
        self.assertEqual(state().tests_by_mangled_function_name, {FUNCTION: {FIRST, SECOND}})
        self.assertEqual(state().duration_by_test, {FIRST: 0.25, SECOND: 1.5})

    @patch("scripts.validation.mutmut_bridge.identity", return_value=TREE)
    def test_cli_requires_explicit_domain_and_input_arguments(self, _):
        complete = self.bridge_arguments()
        for option, values in (
            ("--root", 1),
            ("--package", 1),
            ("--domain", 1),
            ("--durations", 1),
            ("--function", 2),
            ("--coverage", None),
        ):
            start = complete.index(option)
            rest = [] if values is None else complete[start + values + 1 :]
            args = complete[:start] + rest
            with (
                self.subTest(argument=option),
                patch("sys.argv", args),
                patch("sys.stderr", new_callable=StringIO) as error,
            ):
                with self.assertRaises(SystemExit) as stopped:
                    main()
                self.assertEqual(stopped.exception.code, 2)
                self.assertTrue(
                    error.getvalue().endswith(f"the following arguments are required: {option}\n")
                )
        self.assertFalse(Path("mutants/mutmut-stats.json").exists())
