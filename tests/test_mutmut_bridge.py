"""The native coverage handoff uses exactly the installed Mutmut stats format."""

import ast
import json
import runpy
import tempfile
from contextlib import chdir
from io import StringIO
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from mutmut import configuration, stats
from mutmut.state import reset_state, state
from scripts.validation import mutmut_bridge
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

    @patch("scripts.validation.mutmut_bridge.version", return_value="3.10.1")
    def test_stats_refuse_an_unverified_mutmut_version(self, _):
        with self.assertRaisesRegex(ValueError, "verify its private stats format"):
            write_stats({FUNCTION: {FIRST}}, {FIRST: 0.25})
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
        file.write_text(
            '"""Example tool module."""\nclass Other:\n    pass\n\n'
            'class Tool:\n    """The selected tool."""\n'
            "    async def answer(self):\n        return 17\n"
            "    async def unused(self):\n        return 42\n"
        )
        pool = {"acceptance/" + FIRST, "acceptance/" + SECOND}
        routes = pool_routes(
            Path.cwd(),
            Path("."),
            "fixture",
            {str(file): {"8": [OUTSIDE_POOL + "|run"]}},
            [(str(file), "Tool.answer"), (str(file), "Tool.unused")],
            pool,
        )

        self.assertEqual(routes, {"demo.xǁToolǁanswer": pool, "demo.xǁToolǁunused": set()})

    def test_repo_root_selftest_routes_preserve_the_acceptance_prefix(self):
        file = Path("src/demo.py")
        file.write_text("def answer():\n    return 17\n")
        node = "selftests/test_demo.py::test_first"
        routes = pool_routes(
            Path.cwd(),
            Path("."),
            "selftest",
            {str(file): {"2": [node + "|run"]}},
            [(str(file), "answer")],
            {"acceptance/" + node},
        )

        self.assertEqual(routes, {FUNCTION: {"acceptance/" + node}})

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

    def test_routing_refuses_targets_outside_the_packages_python_sources(self):
        invalid_relative = "repository-relative Python source file"
        for path, error in (
            (str(Path.cwd() / "src/demo.py"), invalid_relative),
            ("src/../demo.py", invalid_relative),
            ("src/demo.txt", invalid_relative),
            ("scripts/demo.py", "Python source file under src"),
        ):
            with (
                self.subTest(path=path),
                self.assertRaisesRegex(ValueError, error),
            ):
                pool_routes(Path.cwd(), Path("."), "unit", {}, [(path, "answer")], {FIRST})

    def test_routing_refuses_ambiguous_or_missing_definitions(self):
        file = Path("src/demo.py")
        file.write_text(
            "def answer():\n    return 1\n\ndef answer():\n    return 2\n"
            "\nclass Tool:\n    pass\n\nclass Tool:\n    pass\n"
        )
        for name, message in (
            ("answer", "one source definition for answer"),
            ("missing", "one source definition for missing"),
            ("Missing.answer", "one top-level class named Missing"),
            ("Tool.answer", "one top-level class named Tool"),
        ):
            with (
                self.subTest(name=name),
                self.assertRaisesRegex(ValueError, message),
            ):
                pool_routes(Path.cwd(), Path("."), "unit", {}, [(str(file), name)], {FIRST})

    def test_function_bounds_refuse_a_parser_without_optional_end_positions(self):
        source = b"def answer():\n    return 17\n"
        tree = ast.parse(source)
        tree.body[0].end_lineno = None
        with (
            patch.object(mutmut_bridge.ast, "parse", return_value=tree),
            self.assertRaisesRegex(ValueError, "Missing source end line for answer"),
        ):
            mutmut_bridge.function_bounds(source, "answer")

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

    def sharded_arguments(self):
        args = self.bridge_arguments()
        artifact_dir = Path("baseline")
        artifact_dir.mkdir()
        nodes = (FIRST, OUTSIDE_POOL, "tests/test_demo.py::test_extra", SECOND)
        for shard, node in enumerate(nodes, start=1):
            name = artifact_dir / f"unit-{shard}-4"
            Path(f"unit-{shard}.json").rename(name.with_suffix(".json"))
            name.with_suffix(".roster").write_text(json.dumps({node: shard / 4}))
        durations = args.index("--durations")
        coverage = args.index("--coverage")
        return [
            *args[:durations],
            *args[durations + 2 : coverage],
            "--baseline-dir",
            str(artifact_dir),
        ]

    @patch("scripts.validation.mutmut_bridge.identity", return_value=TREE)
    def test_bridge_joins_the_timings_and_coverage_of_every_named_baseline_shard(self, _):
        with patch("sys.argv", self.sharded_arguments()):
            main()

        reset_state()
        self.assertTrue(stats.load_stats())
        self.assertEqual(state().tests_by_mangled_function_name, {FUNCTION: {FIRST, SECOND}})
        self.assertEqual(
            state().duration_by_test,
            {
                FIRST: 0.25,
                OUTSIDE_POOL: 0.5,
                "tests/test_demo.py::test_extra": 0.75,
                SECOND: 1.0,
            },
        )

    @patch("scripts.validation.mutmut_bridge.identity", return_value=TREE)
    def test_bridge_refuses_missing_or_overlapping_shard_rosters(self, _):
        args = self.sharded_arguments()
        path = Path("baseline/unit-4-4.roster")
        path.unlink()
        with (
            patch("sys.argv", args),
            self.assertRaisesRegex(ValueError, "Incomplete named baseline shards"),
        ):
            main()
        path.write_text(json.dumps({FIRST: 9.0}))
        with patch("sys.argv", args), self.assertRaisesRegex(ValueError, "Duplicate baseline node"):
            main()
        self.assertFalse(Path("mutants/mutmut-stats.json").exists())

    @patch("scripts.validation.mutmut_bridge.identity", return_value=TREE)
    def test_bridge_refuses_coverage_paired_with_the_wrong_timing_shard(self, _):
        args = self.sharded_arguments()
        first = Path("baseline/unit-1-4.json")
        last = Path("baseline/unit-4-4.json")
        first_content, last_content = first.read_bytes(), last.read_bytes()
        first.write_bytes(last_content)
        last.write_bytes(first_content)

        with (
            patch("sys.argv", args),
            self.assertRaisesRegex(ValueError, "does not match its shard"),
        ):
            main()
        self.assertFalse(Path("mutants/mutmut-stats.json").exists())

    @patch("scripts.validation.mutation_coverage.identity", return_value=TREE)
    def test_cli_writes_readable_stats_from_all_coverage_shards(self, _):
        with Path("pyproject.toml").open("a") as config:
            config.write('mutants_dir = "scratch/mutants"\n')
        with (
            patch("sys.argv", self.bridge_arguments()),
            patch("sys.stdout", new_callable=StringIO) as output,
        ):
            runpy.run_path(mutmut_bridge.__file__, run_name="__main__")

        self.assertEqual(output.getvalue(), "scratch/mutants/mutmut-stats.json\n")
        reset_state()
        self.assertTrue(stats.load_stats())
        self.assertEqual(state().tests_by_mangled_function_name, {FUNCTION: {FIRST, SECOND}})
        self.assertEqual(state().duration_by_test, {FIRST: 0.25, SECOND: 1.5})

    @patch("scripts.validation.mutmut_bridge.identity", return_value=TREE)
    def test_cli_refuses_incomplete_duplicate_or_foreign_shards_without_writing_stats(self, _):
        args = self.bridge_arguments()
        foreign = json.loads(Path("unit-1.json").read_text())
        foreign.update(domain="fixture", shard="1/1")
        Path("fixture-1.json").write_text(json.dumps(foreign))
        for case, argv, message in (
            ("incomplete", args[:-2], "Incomplete coverage shards for unit"),
            (
                "duplicate",
                [*args, "--coverage", "unit-1.json"],
                "Unexpected or duplicate unit coverage fragment",
            ),
            (
                "foreign domain",
                [*args, "--coverage", "fixture-1.json"],
                "Unexpected or duplicate unit coverage fragment",
            ),
        ):
            with self.subTest(case=case), patch("sys.argv", argv):
                with self.assertRaisesRegex(ValueError, message):
                    main()
                self.assertFalse(Path("mutants/mutmut-stats.json").exists())

    @patch("scripts.validation.mutmut_bridge.identity", return_value=TREE)
    def test_cli_requires_explicit_domain_and_input_arguments(self, _):
        complete = self.bridge_arguments()
        for option, values, diagnostic in (
            ("--root", 1, "the following arguments are required: --root"),
            ("--package", 1, "the following arguments are required: --package"),
            ("--domain", 1, "the following arguments are required: --domain"),
            ("--durations", 1, "--coverage requires --durations"),
            ("--function", 2, "the following arguments are required: --function"),
            ("--coverage", None, "one of the arguments --coverage --baseline-dir is required"),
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
                self.assertTrue(error.getvalue().endswith(f"error: {diagnostic}\n"))
        self.assertFalse(Path("mutants/mutmut-stats.json").exists())
