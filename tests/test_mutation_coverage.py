"""Shared CI baselines retain local routes and reject unusable inputs at the CLI."""

import ast
import json
import subprocess
import sys
import tempfile
import tomllib
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

from coverage import CoverageData
from pdm_launch import create_project, pdm_run
from scripts.validation.mutation_coverage import SHARDS, export, identity, load
from scripts.validation.mutation_gate import schedule
from scripts.validation.mutation_run import baseline, environment, run_domain, selection
from scripts.validation.mutation_source import candidates
from scripts.validation.mutation_test_scope import changed_tests

from test_mutation_gate import ROOT, cli, project


def repository(root):
    project(root, "def answer():\n    return True\n")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)  # noqa: S607
    subprocess.run(["git", "add", "."], cwd=root, check=True)  # noqa: S607
    subprocess.run(
        [  # noqa: S607 - fixed fixture command; no hooks exist in this owned repository
            "git",
            "-c",
            "user.name=Test role",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "test: coverage tree",
        ],
        cwd=root,
        check=True,
    )


def fragments(root, directory):
    directory.mkdir()
    for domain, count in SHARDS.items():
        node = {
            "unit": "tests/test_example.py",
            "selftest": "selftests/test_harness.py",
            "fixture": "tests/test_contract.py",
        }[domain]
        for index in range(1, count + 1):
            data_file = root / f".coverage-{domain}-{index}"
            data = CoverageData(basename=str(data_file))
            data.set_context(f"{node}::test_value|run")
            data.add_lines({str(root / "src/example.py"): {2}})
            data.write()
            export(
                root, data_file, domain, f"{index}/{count}", directory / f"{domain}-{index}.json"
            )


FOLDERS = {"unit": "tests", "selftest": "acceptance/selftests", "fixture": "acceptance/tests"}


def partition_project(root):
    repository(root)
    for domain, count in SHARDS.items():
        folder = root / FOLDERS[domain]
        for path in folder.glob("test_*.py"):
            path.unlink()
        (folder / "test_value.py").write_text(
            "import example\n"
            + "".join(
                f"def test_{index}():\n    assert example.answer() is True\n"
                for index in range(1, count + 1)
            )
        )
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)  # noqa: S607
    subprocess.run(
        [  # noqa: S607 - fixed fixture commit
            "git",
            "-c",
            "user.name=Test role",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "test: partition fixtures",
        ],
        cwd=root,
        check=True,
    )


def expected_nodes():
    return {
        domain: sorted(
            [
                f"{Path(FOLDERS[domain]).name}/test_value.py::test_{index}"
                for index in range(1, count + 1)
            ]
        )
        for domain, count in SHARDS.items()
    }


CHILD_SOURCE = "def answer():\n    return True\n\n\ndef child():\n    return 'child-only'\n"
CHILD_TEST = (
    "import subprocess, sys, tempfile\n"
    "def test_child():\n"
    "    with tempfile.TemporaryDirectory() as elsewhere:\n"
    "        done = subprocess.run(\n"
    "            [sys.executable, '-c', 'import example; example.child()'], cwd=elsewhere\n"
    "        )\n"
    "    assert done.returncode == 0\n"
)


def coverage_command(*arguments, timeout=30):
    return pdm_run(
        "python",
        "-m",
        "scripts.validation.mutation_coverage",
        *arguments,
        cwd=ROOT,
        timeout=timeout,
    )


def coverage_cli(*arguments):
    return coverage_command(*arguments, timeout=60)


def produce(root, config, *tests):
    """Run a real producer as CI does: subject probe, shared config, child coverage startup."""
    env = environment(root, root / "tmp")  # drops inherited COVERAGE_* settings
    env["COVERAGE_PROCESS_START"] = str(config)
    return subprocess.run(  # noqa: S603 - the CI producer command, owned paths
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "scripts.validation.mutation_probe",
            "-p",
            "no:cacheprovider",
            "-n",
            "0",
            "--cov",
            f"--cov-config={config}",
            "--cov-context=test",
            "--cov-fail-under=0",
            "--cov-report=",
            *tests,
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def ordinary_coverage_project(root):
    project(root, CHILD_SOURCE)
    create_project(root)
    (root / "acceptance/pyproject.toml").write_bytes(
        (ROOT / "acceptance/pyproject.toml").read_bytes()
    )
    elsewhere = root / "elsewhere"
    elsewhere.mkdir()
    for name in ("tests/test_example.py", "acceptance/selftests/test_harness.py"):
        (root / name).write_text(
            "import subprocess, sys\n"
            "def test_child():\n"
            "    done = subprocess.run([sys.executable, '-c', "
            f"'import example; example.child()'], cwd={str(elsewhere)!r}, timeout=10)\n"
            "    assert done.returncode == 0\n"
        )


def ordinary_coverage_run(root, command, destination=None):
    env = environment(root, root / "tmp")
    if destination is not None:
        env["COVERAGE_FILE"] = str(destination)
    return pdm_run(
        command,
        "--cov-reset",
        "--cov=example",
        "--cov-fail-under=0",
        "--cov-report=",
        timeout=60,
        project=root,
        environment=env,
    )


class NestedSchedulerCoverageTest(unittest.TestCase):
    def test_nested_scheduler_records_original_worker_source_under_the_outer_call(self):
        # Given a baseline test running a nested mutation controller, its original worker
        # source belongs to that outer call; scratch-mutated subject code belongs to no baseline.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project(root, "def answer():\n    return True\n")
            (root / "tests/test_nested.py").write_text(
                "from pathlib import Path\nfrom types import SimpleNamespace\n"
                "from scripts.validation.mutation_gate import schedule\n"
                "from scripts.validation.mutation_source import candidates\n"
                "def test_nested():\n"
                "    root = Path(__file__).parents[1]\n"
                "    mutants, _ = candidates(\n"
                "        'src/example.py', (root / 'src/example.py').read_bytes())\n"
                "    node = 'tests/test_example.py::test_value'\n"
                "    mapping = {'unit': {'src/example.py': {2: [node + '|run']}}}\n"
                "    args = SimpleNamespace(timeout=20, workers=1, changed_tests={node})\n"
                "    rows = schedule(root, mutants[:1], mapping, args)\n"
                "    assert rows[0]['outcome'] == 'KILLED'\n"
                "    assert rows[0]['test_kills'] == {'unit': [node]}\n"
            )
            config = root / ".coveragerc"
            config.write_text(
                "[run]\nbranch = True\npatch = subprocess\n"
                "context = ${MUTATION_COVERAGE_CONTEXT-}\n"
                f"data_file = {root / '.coverage'}\n"
                f"source =\n    {ROOT / 'scripts'}\n    {root / 'src'}\n"
            )
            result = produce(root, config, "tests/test_nested.py")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            data = CoverageData(basename=str(root / ".coverage"))
            data.read()
            source = ROOT / "scripts/validation/mutation_gate.py"
            worker_line = next(
                node.lineno
                for node in ast.walk(ast.parse(source.read_text()))
                if isinstance(node, ast.keyword) and node.arg == "changed"
            )
            self.assertEqual(
                data.contexts_by_lineno(str(source)).get(worker_line, []),
                [
                    "tests/test_nested.py::test_nested|run",
                ],
            )
            # The outer checkout may itself be a mutation scratch. Only paths outside the
            # configured source roots represent leakage from this controller's subjects.
            self.assertEqual(
                {
                    name
                    for name in data.measured_files()
                    if not any(
                        Path(name).is_relative_to(allowed)
                        for allowed in (ROOT / "scripts", root / "src")
                    )
                },
                set(),
            )


class OrdinaryCoverageTest(unittest.TestCase):
    def test_ordinary_commands_keep_combined_child_data_in_owned_scratch(self):
        for command, domain in (("test", "unit"), ("acceptance-selftest", "harness")):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                ordinary_coverage_project(root)
                destination = root / "tmp/coverage" / domain / ".coverage"
                for _repeat in range(2):
                    result = ordinary_coverage_run(root, command)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertTrue(destination.is_file(), result.stdout + result.stderr)
                    data = CoverageData(basename=str(destination))
                    data.read()
                    self.assertIn(6, data.lines(str(root / "src/example.py")) or [])
                    self.assertEqual(list(root.rglob(".coverage*")), [destination])

    def test_explicit_data_destination_remains_owned_by_the_consumer(self):
        for command in ("test", "acceptance-selftest"):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                ordinary_coverage_project(root)
                destination = root / "consumer/.coverage"
                result = ordinary_coverage_run(root, command, destination)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                data = CoverageData(basename=str(destination))
                data.read()
                self.assertIn(6, data.lines(str(root / "src/example.py")) or [])
                self.assertEqual(list(root.rglob(".coverage*")), [destination])

    def test_missing_project_root_refuses_configuration_before_output(self):
        for name in ("pyproject.toml", "acceptance/pyproject.toml"):
            with self.subTest(config=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                result = subprocess.run(  # noqa: S603 - installed coverage, exact tracked config
                    [
                        sys.executable,
                        "-c",
                        "import coverage,sys; coverage.Coverage(config_file=sys.argv[1])",
                        str(ROOT / name),
                    ],
                    cwd=root,
                    env=environment(root, root / "tmp"),
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("PDM_PROJECT_ROOT", result.stderr)
                self.assertEqual(list(root.rglob(".coverage*")), [])
                settings = tomllib.loads((ROOT / name).read_text())["tool"]["coverage"]["run"]
                domain = "unit" if name == "pyproject.toml" else "harness"
                self.assertEqual(
                    settings["data_file"], f"${{PDM_PROJECT_ROOT?}}/tmp/coverage/{domain}/.coverage"
                )


def verdict_rows(rows):
    return [(row["outcome"], row.get("node"), row.get("kind")) for row in rows]


def cli_mutants(result):
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    return [row for row in rows if "site" in row]


SCOPE_SOURCE = (
    "def answer():\n    return True\n\n\n"
    "def unrelated(value):\n    return value == 1\n\n\n"
    "def edited():\n    return True\n"
)
SCOPE_TESTS = (
    "import example\n\n"
    "def test_changed():\n    assert example.answer()\n\n\n"
    "def test_untouched():\n    assert example.unrelated(1)\n"
)
SCOPE_UNIT_CLASS = (
    "import unittest, example\n"
    "class TestValue(unittest.TestCase):\n"
    "    def test_value(self):\n"
    "        self.assertTrue(example.answer())\n"
)
SCOPE_PARAMETER_CLASS = (
    "import pytest, example\n"
    "class TestValue:\n"
    "    @pytest.mark.parametrize('value', [True])\n"
    "    def test_value(self, value):\n"
    "        assert example.answer() is value\n"
)


def scope_commit(root):
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)  # noqa: S607
    subprocess.run(
        [  # noqa: S607 - fixed fixture commit; no hooks exist in the owned repository
            "git",
            "-c",
            "user.name=Test role",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "test: changed-test scope",
        ],
        cwd=root,
        check=True,
    )
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"],  # noqa: S607 - fixed fixture Git read
        cwd=root,
        text=True,
    ).strip()


def scope_project(root, source=SCOPE_SOURCE):
    repository(root)
    (root / "src/example.py").write_text(source)
    (root / "tests/test_example.py").write_text(SCOPE_TESTS)
    return scope_commit(root)


def scope_fragments(root, mapping):
    """Keep the real thirteen-shard contract, with distinct unchanged-test coverage."""
    output = root / "coverage"
    fragments(root, output)
    defaults = {
        "unit": "tests/test_example.py::test_untouched",
        "selftest": "selftests/test_harness.py::test_harness",
        "fixture": "tests/test_contract.py::test_contract",
    }
    for path in output.glob("*.json"):
        record = json.loads(path.read_text())
        domain = record["domain"]
        record["mapping"] = mapping.get(
            domain, {"src/example.py": {"6": [f"{defaults[domain]}|run"]}}
        )
        path.write_text(json.dumps(record))


def scope_domain_project(root):
    scope_project(root)
    for domain, folder in FOLDERS.items():
        (root / folder / "test_scope.py").write_text(
            SCOPE_UNIT_CLASS if domain == "unit" else SCOPE_PARAMETER_CLASS
        )
    return scope_commit(root)


def scope_domain_mapping(changed_domain):
    mapping = {}
    for domain, folder in FOLDERS.items():
        node = f"{Path(folder).name}/test_scope.py::TestValue::test_value"
        suffixes = ("",) if domain == "unit" else ("[True]", "[False]")
        line = "2" if domain == changed_domain else "6"
        mapping[domain] = {"src/example.py": {line: [f"{node}{suffix}|run" for suffix in suffixes]}}
    return mapping


class ChangedTestIdentityTest(unittest.TestCase):
    def test_definitions_and_shared_setup_select_only_their_owning_test_identities(self):
        # Changed identities are a Git/AST contract independent of coverage: a class setup
        # selects that class, while a shared helper selects the surviving module tests.
        before = (
            "import unittest\ndef test_global():\n    assert True\n"
            "class A(unittest.TestCase):\n    def setUp(self):\n        self.expected = 1\n"
            "    def test_one(self):\n        assert self.expected == 1\n"
            "class B(unittest.TestCase):\n    def test_two(self):\n        assert True\n"
            "class Support:\n    value = 1\n"
        )
        all_nodes = {"test_global", "A::test_one", "B::test_two"}
        cases = (
            ("tests/fixtures/document.yaml", "items:\n  - before\n", "items:\n  - after\n", set()),
            (
                "tests/test_identity.py",
                before,
                before.replace("assert self.expected == 1", "assert self.expected == 2"),
                {"A::test_one"},
            ),
            (
                "tests/test_identity.py",
                before,
                before.replace("self.expected = 1", "self.expected = 2"),
                {"A::test_one"},
            ),
            ("tests/test_identity.py", before, before.replace("value = 1", "value = 2"), all_nodes),
        )
        for file, original, updated, expected in cases:
            with (
                self.subTest(file=file, expected=expected),
                tempfile.TemporaryDirectory() as directory,
            ):
                root = Path(directory).resolve()
                scope_project(root)
                target = root / file
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(original)
                base = scope_commit(root)
                target.write_text(updated)
                head = scope_commit(root)
                self.assertEqual(
                    changed_tests(root, base, head), {f"{file}::{node}" for node in expected}
                )

    def test_only_safe_new_bindings_are_isolated_from_surviving_tests(self):
        # A new helper default or binding may execute or shadow a prior name. Only the
        # documented literal/known-name/explicit-import additions can be isolated.
        before = (
            "def test_one(value=True):\n    assert len([value]) == 1\n"
            "def test_two():\n    assert True\n"
        )
        cases = (
            ("VALUE = 1\n", False),
            ("value = False\n", False),  # A module binding cannot shadow the local parameter.
            ("VALUE = make_value()\n", True),
            ("make_value()\n", True),
            ("def helper(value=True):\n    return value\n", False),
            ("VALUE = True\ndef helper(value=VALUE):\n    return value\n", False),
            ("def helper(*, required):\n    return required\n", False),
            ("def helper(value=UNKNOWN):\n    return value\n", True),
            ("def helper(value=make_value()):\n    return value\n", True),
            ("def len(value):\n    return 0\n", True),
            ("import math as len\n", True),
            ("from math import tau as len\n", True),
            ("import math as new_math\n", False),
            ("def pytest_runtest_setup(item):\n    item.marked = True\n", True),
            ("class Helper:\n    value = 1\n", True),
        )
        for addition, shared in cases:
            with self.subTest(addition=addition), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                scope_project(root)
                target = root / "tests/test_bindings.py"
                target.write_text(before)
                base = scope_commit(root)
                target.write_text(addition + before)
                head = scope_commit(root)
                expected = (
                    {"tests/test_bindings.py::test_one", "tests/test_bindings.py::test_two"}
                    if shared
                    else set()
                )
                self.assertEqual(changed_tests(root, base, head), expected)

    def test_wildcard_exports_cannot_make_a_shadowing_binding_isolated(self):
        # A wildcard import can supply the name a new literal replaces. The unchanged
        # assertion still depends on that module binding and must enter the changed cohort.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            scope_project(root)
            target = root / "tests/test_wildcard.py"
            before = "from math import *\ndef test_value():\n    assert tau > 0\n"
            target.write_text(before)
            base = scope_commit(root)
            target.write_text(
                "from math import *\ntau = -1\ndef test_value():\n    assert tau > 0\n"
            )
            head = scope_commit(root)
            self.assertEqual(
                changed_tests(root, base, head), {"tests/test_wildcard.py::test_value"}
            )


class ChangedTestCatalogueTest(unittest.TestCase):
    def catalogue(self, root, base):
        result = cli(
            root,
            "--base",
            base,
            "--head",
            "HEAD",
            "--coverage-dir",
            str(root / "coverage"),
            "--catalogue-only",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertFalse((root / "tmp/mutation-runs").exists())
        return rows[-1]["outcome"], rows[-1]["mutants"]

    def test_added_or_strengthened_tests_select_only_the_production_they_cover(self):
        # Given unchanged production and distinct unchanged-test coverage, when a test is
        # added or strengthened, then only its three production mutations enter the gate.
        for change in ("added", "strengthened"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                base = scope_project(root)
                path = root / "tests/test_example.py"
                if change == "added":
                    path = root / "tests/test_added.py"
                    path.write_text(
                        "import example\ndef test_changed():\n    assert example.answer()\n"
                    )
                else:
                    path.write_text(
                        SCOPE_TESTS.replace("example.answer()", "example.answer() is True")
                    )
                scope_commit(root)
                scope_fragments(
                    root,
                    {
                        "unit": {
                            "src/example.py": {
                                "2": [f"{path.relative_to(root)}::test_changed|run"],
                                "6": ["tests/test_example.py::test_untouched|run"],
                            }
                        }
                    },
                )

                self.assertEqual(self.catalogue(root, base), ("CATALOGUE", 3))

    def test_test_coverage_is_unioned_with_changed_production_without_duplicate_sites(self):
        # Given a production edit and a strengthened test covering both edited and unchanged
        # functions, when catalogued, then both functions occur once and unrelated tests do not.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            base = scope_project(root)
            (root / "src/example.py").write_text(
                SCOPE_SOURCE.replace("return True\n", "return False\n", 1)
            )
            (root / "tests/test_example.py").write_text(
                SCOPE_TESTS.replace("example.answer()", "example.answer() is False")
            )
            scope_commit(root)
            scope_fragments(
                root,
                {
                    "unit": {
                        "src/example.py": {
                            "2": ["tests/test_example.py::test_changed|run"],
                            "6": ["tests/test_example.py::test_untouched|run"],
                            "10": ["tests/test_example.py::test_changed|run"],
                        }
                    }
                },
            )

            self.assertEqual(self.catalogue(root, base), ("CATALOGUE", 6))

    def test_test_only_catalogue_diagnostics_exclude_unchanged_test_files(self):
        # Given coverage from changed and unchanged tests in separate production files,
        # when the CLI discovers test-only work, then diagnostics stay in the changed scope.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            scope_project(root)
            (root / "src/untouched.py").write_text("def answer():\n    return True\n")
            base = scope_commit(root)
            (root / "tests/test_example.py").write_text(
                SCOPE_TESTS.replace("example.answer()", "example.answer() is True")
            )
            scope_commit(root)
            scope_fragments(
                root,
                {
                    "unit": {
                        "src/example.py": {"2": ["tests/test_example.py::test_changed|run"]},
                        "src/untouched.py": {"2": ["tests/test_example.py::test_untouched|run"]},
                    }
                },
            )

            result = cli(
                root, "--base", base, "--coverage-dir", str(root / "coverage"), "--catalogue-only"
            )

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(
                [json.loads(line) for line in result.stderr.splitlines()],
                [
                    {
                        "file": "src/example.py",
                        "line": line,
                        "operator": "return:True",
                        "outcome": "NO_OP",
                    }
                    for line in (2, 10)
                ],
            )

    def test_test_coverage_selects_only_the_three_production_roots(self):
        # Given coverage of both production and support files, when a test changes, then
        # only Python modules under src/, scripts/ and acceptance/src/ are mutation subjects.
        for folder in ("src", "scripts", "acceptance/src"):
            with self.subTest(folder=folder), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                scope_project(root)
                names = [
                    f"{folder}/covered.py",
                    "docs/covered.py",
                    "tests/helper.py",
                    "acceptance/selftests/helper.py",
                ]
                for name in names:
                    path = root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("def covered():\n    return True\n")
                base = scope_commit(root)
                (root / "tests/test_example.py").write_text(
                    SCOPE_TESTS.replace("example.answer()", "example.answer() is True")
                )
                scope_commit(root)
                scope_fragments(
                    root,
                    {
                        "unit": {
                            name: {"2": ["tests/test_example.py::test_changed|run"]}
                            for name in names
                        }
                    },
                )

                self.assertEqual(self.catalogue(root, base), ("CATALOGUE", 3))

    def test_class_and_parameter_nodes_keep_their_repository_domain_identity(self):
        # Given matching class/method names in all domains, when one changes, then domain
        # prefixes and parameter suffixes identify only that test's production coverage.
        for domain in SHARDS:
            with self.subTest(domain=domain), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                base = scope_domain_project(root)
                path = root / FOLDERS[domain] / "test_scope.py"
                changed = SCOPE_UNIT_CLASS.replace(
                    "assertTrue(example.answer())", "assertIs(example.answer(), True)"
                )
                if domain != "unit":
                    changed = SCOPE_PARAMETER_CLASS.replace("[True]", "[True, False]")
                path.write_text(changed)
                scope_commit(root)
                scope_fragments(root, scope_domain_mapping(domain))

                self.assertEqual(self.catalogue(root, base), ("CATALOGUE", 3))

    def test_deleting_an_assertion_inside_a_surviving_test_changes_its_scope(self):
        # Given two assertions in a surviving test, when one is deleted with no added lines,
        # then that test's production sites still enter the catalogue.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            scope_project(root)
            before = SCOPE_TESTS.replace(
                "    assert example.answer()\n",
                "    assert example.answer()\n    assert example.answer() is True\n",
            )
            path = root / "tests/test_example.py"
            path.write_text(before)
            base = scope_commit(root)
            path.write_text(before.replace("    assert example.answer()\n", ""))
            scope_commit(root)
            scope_fragments(
                root,
                {"unit": {"src/example.py": {"2": ["tests/test_example.py::test_changed|run"]}}},
            )

            self.assertEqual(self.catalogue(root, base), ("CATALOGUE", 3))

    def test_removed_tests_do_not_mark_the_next_surviving_test_as_changed(self):
        # Given a removed test immediately before an unchanged survivor, when another test
        # changes, then neither the removed test nor its new-line neighbour widens selection.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            scope_project(root)
            path = root / "tests/test_removed.py"
            removed = "def test_removed():\n    assert example.edited() is True\n\n"
            survivor = "def test_survivor():\n    assert example.unrelated(1)\n"
            path.write_text("import example\n" + removed + survivor)
            base = scope_commit(root)
            path.write_text("import example\n" + survivor)
            (root / "tests/test_example.py").write_text(
                SCOPE_TESTS.replace("example.answer()", "example.answer() is True")
            )
            scope_commit(root)
            scope_fragments(
                root,
                {
                    "unit": {
                        "src/example.py": {
                            "2": ["tests/test_example.py::test_changed|run"],
                            "6": ["tests/test_removed.py::test_survivor|run"],
                        }
                    }
                },
            )

            self.assertEqual(self.catalogue(root, base), ("CATALOGUE", 3))

    def test_changed_tests_retain_the_untraced_default_argument_body_fallback(self):
        # Given an untraced default and per-test coverage only on its function body, when
        # the caller's test changes, then the default mutation is selected with the body.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = "def answer(\n    enabled=True,\n):\n    return enabled\n"
            base = scope_project(root, source)
            (root / "tests/test_example.py").write_text(
                SCOPE_TESTS.replace("example.answer()", "example.answer() is True")
            )
            scope_commit(root)
            scope_fragments(
                root,
                {"unit": {"src/example.py": {"4": ["tests/test_example.py::test_changed|run"]}}},
            )

            self.assertEqual(self.catalogue(root, base), ("CATALOGUE", 4))

    def test_changed_shared_constants_or_helpers_select_all_surviving_module_tests(self):
        # Given unchanged tests using a shared expected value, when that constant or helper
        # changes, then coverage from both surviving tests enters the catalogue.
        before = (
            "import example\n"
            "EXPECTED = True\n\n"
            "def expected():\n    return EXPECTED\n\n"
            "def test_answer():\n    assert example.answer() is expected()\n\n"
            "def test_unrelated():\n    assert example.unrelated(1) is expected()\n"
        )
        for original, replacement in (
            ("EXPECTED = True", "EXPECTED = False"),
            ("return EXPECTED", "return not EXPECTED"),
        ):
            with self.subTest(change=original), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                scope_project(root)
                path = root / "tests/test_shared.py"
                path.write_text(before)
                base = scope_commit(root)
                path.write_text(before.replace(original, replacement))
                scope_commit(root)
                scope_fragments(
                    root,
                    {
                        "unit": {
                            "src/example.py": {
                                "2": ["tests/test_shared.py::test_answer|run"],
                                "6": ["tests/test_shared.py::test_unrelated|run"],
                            }
                        }
                    },
                )

                self.assertEqual(self.catalogue(root, base), ("CATALOGUE", 10))

    def test_isolated_new_helper_and_constant_do_not_select_unchanged_legacy_tests(self):
        # Given an unchanged legacy test, when a new caller adds an explicit support import,
        # pure helper and literal value, then only its production sites are selected.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            scope_project(root)
            path = root / "tests/test_isolated.py"
            legacy = "def test_legacy():\n    assert example.unrelated(1)\n"
            path.write_text("import example\n\n" + legacy)
            base = scope_commit(root)
            path.write_text(
                "import example\n"
                "from math import isfinite\n"
                "EXPECTED = True\n\n"
                "def expected(value=EXPECTED):\n    return value\n\n"
                + legacy
                + "\ndef test_added():\n    assert isfinite(1) and example.answer() is expected()\n"
            )
            scope_commit(root)
            scope_fragments(
                root,
                {
                    "unit": {
                        "src/example.py": {
                            "2": ["tests/test_isolated.py::test_added|run"],
                            "6": ["tests/test_isolated.py::test_legacy|run"],
                        }
                    }
                },
            )

            self.assertEqual(self.catalogue(root, base), ("CATALOGUE", 3))

    def test_isolated_additions_do_not_select_legacy_tests_using_owned_exec_namespaces(self):
        # Executing an expression in an explicit private mapping does not inspect the test
        # module's new bindings. Its unchanged caller must not expand the changed-test scope.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            scope_project(root)
            path = root / "tests/test_namespace.py"
            legacy = (
                "def test_legacy():\n    namespace = {}\n"
                "    exec('value = 1', namespace)\n"
                "    assert example.unrelated(namespace['value'])\n"
            )
            path.write_text("import example\n\n" + legacy)
            base = scope_commit(root)
            path.write_text(
                "import example\nEXPECTED = True\n\n"
                + legacy
                + "\ndef test_added():\n    assert example.answer() is EXPECTED\n"
            )
            scope_commit(root)
            scope_fragments(
                root,
                {
                    "unit": {
                        "src/example.py": {
                            "2": ["tests/test_namespace.py::test_added|run"],
                            "6": ["tests/test_namespace.py::test_legacy|run"],
                        }
                    }
                },
            )
            self.assertEqual(self.catalogue(root, base), ("CATALOGUE", 3))

    def test_added_pytest_or_unittest_module_hooks_select_all_surviving_tests(self):
        # These named hooks are executed by the test framework, not isolated support helpers.
        # Adding one changes the setup of every surviving test in its module.
        before = (
            "import example\ndef test_answer():\n    assert example.answer()\n"
            "def test_other():\n    assert example.unrelated(1)\n"
        )
        for hook in (
            "setup_module",
            "teardown_module",
            "setup_function",
            "teardown_function",
            "setUpModule",
            "tearDownModule",
        ):
            with self.subTest(hook=hook), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                scope_project(root)
                target = root / "tests/test_hooks.py"
                target.write_text(before)
                base = scope_commit(root)
                target.write_text(before + f"\ndef {hook}(*args):\n    example.state = True\n")
                scope_commit(root)
                scope_fragments(
                    root,
                    {
                        "unit": {
                            "src/example.py": {
                                "2": ["tests/test_hooks.py::test_answer|run"],
                                "6": ["tests/test_hooks.py::test_other|run"],
                            }
                        }
                    },
                )
                self.assertEqual(self.catalogue(root, base), ("CATALOGUE", 10))


class SharedCoverageTest(unittest.TestCase):
    def test_fragment_counts_match_the_real_ci_matrix_independently(self):
        self.assertEqual(SHARDS, {"unit": 4, "selftest": 8, "fixture": 1})

    def test_export_rejects_bad_shards_and_unattributed_data_without_creating_fragments(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            repository(root)
            data_file = root / ".coverage"
            data = CoverageData(basename=str(data_file))
            data.set_context("tests/test_example.py::test_value|run")
            data.add_lines({str(root / "src/example.py"): {2}})
            data.write()
            for shard in ("1/3", "0/4", "5/4"):
                with self.subTest(shard=shard):
                    with self.assertRaisesRegex(ValueError, "shard membership"):
                        export(root, data_file, "unit", shard, root / "bad.json")
                    self.assertFalse((root / "bad.json").exists())
            output = root / "nested/deeper/piece.json"
            export(root, data_file, "unit", "1/4", output)
            export(root, data_file, "unit", "1/4", output)
            self.assertTrue(output.is_file())
            data.erase()
            data.set_context("")
            data.add_lines({str(root / "src/example.py"): {2}})
            data.write()
            with self.assertRaisesRegex(ValueError, "no per-test call contexts"):
                export(root, data_file, "unit", "1/4", root / "unattributed.json")
            self.assertFalse((root / "unattributed.json").exists())

    def test_export_requires_each_argument_and_output_path_at_the_cli(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for missing in ("--data", "--shard", "--output"):
                arguments = {
                    "--data": str(root / "data"),
                    "--shard": "1/4",
                    "--output": str(root / "out"),
                }
                arguments.pop(missing)
                command = ["export", "unit", *[part for pair in arguments.items() for part in pair]]
                result = coverage_command(*command)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                if missing == "--output":
                    self.assertIn("--output", result.stderr)
                else:
                    self.assertEqual(
                        json.loads(result.stdout),
                        {
                            "outcome": "INFRA",
                            "message": "Coverage export requires --data and --shard",
                        },
                    )

    def test_configure_writes_the_shared_child_context_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "nested/config"
            result = coverage_command("configure", "unit", "--output", str(output))
            self.assertTrue((output / ".coveragerc").is_file(), result.stdout + result.stderr)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn(
                "context = ${MUTATION_COVERAGE_CONTEXT-}", (output / ".coveragerc").read_text()
            )
            repeated = coverage_command("configure", "unit", "--output", str(output))
            self.assertEqual(repeated.returncode, 0, repeated.stdout + repeated.stderr)

    def test_each_producer_configuration_names_its_own_absolute_data_file(self):
        # Unit writes beside the repository; self-test and fixture producers run in separate
        # jobs, each writing acceptance/.coverage in its own workspace.
        with tempfile.TemporaryDirectory(prefix="producer root ") as directory:
            root = Path(directory).resolve()
            for domain, folder in (
                ("unit", ""),
                ("selftest", "acceptance/"),
                ("fixture", "acceptance/"),
            ):
                with self.subTest(domain=domain):
                    output = root / f"config {domain}"
                    result = coverage_cli(
                        "configure", domain, "--root", str(root), "--output", str(output)
                    )
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(
                        (output / ".coveragerc").read_text(),
                        "[run]\nbranch = True\ncore = ctrace\npatch = subprocess\n"
                        "context = ${MUTATION_COVERAGE_CONTEXT-}\n"
                        f"source =\n    {root}/src\n    {root}/scripts\n    {root}/acceptance/src\n"
                        f"data_file = {root}/{folder}.coverage\n",
                    )

    def test_a_producer_keeps_coverage_of_children_started_in_another_directory(self):
        # Given a test whose child process runs from another temporary directory, the
        # producer's exported mapping must still credit that test with the child's line.
        with tempfile.TemporaryDirectory(prefix="producer root ") as directory:
            root = Path(directory).resolve()
            repository(root)
            (root / "src/example.py").write_text(CHILD_SOURCE)
            (root / "tests/test_child.py").write_text(CHILD_TEST)
            config = root / "tmp/mutation-config"
            configured = coverage_cli(
                "configure", "unit", "--root", str(root), "--output", str(config)
            )
            self.assertEqual(configured.returncode, 0, configured.stdout + configured.stderr)
            produced = produce(
                root, config / ".coveragerc", "tests/test_example.py", "tests/test_child.py"
            )
            self.assertEqual(produced.returncode, 0, produced.stdout + produced.stderr)
            exported = coverage_cli(
                "export",
                "unit",
                "--root",
                str(root),
                "--data",
                str(root / ".coverage"),
                "--shard",
                "1/4",
                "--output",
                str(root / "unit.json"),
            )
            self.assertEqual(exported.returncode, 0, exported.stdout + exported.stderr)
            lines = json.loads((root / "unit.json").read_text())["mapping"]["src/example.py"]
            self.assertEqual(lines.get("6"), ["tests/test_child.py::test_child|run"])
            self.assertFalse((root / "acceptance/.coverage").exists())

    def test_check_reports_missing_producer_data_as_structured_infrastructure(self):
        with tempfile.TemporaryDirectory() as directory:
            result = coverage_command("check", "unit", "--output", str(Path(directory) / "absent"))
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertTrue(result.stdout.strip(), "Missing structured INFRA result")
            record = json.loads(result.stdout)
            self.assertEqual(set(record), {"outcome", "message"})
            self.assertEqual(record["outcome"], "INFRA")
            self.assertIn("Missing coverage directory", record["message"])

    def test_real_sharded_coverage_matches_local_routes_and_mutant_verdict(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            partition_project(root)
            local = baseline(root, 30)
            output = root / "coverage"
            for domain, count in SHARDS.items():
                prefix = Path(FOLDERS[domain]).name
                for index in range(1, count + 1):
                    outcome, data = run_domain(
                        root, domain, [f"{prefix}/test_value.py::test_{index}"], 30, baseline=True
                    )
                    self.assertEqual(outcome["outcome"], "SURVIVED", outcome)
                    export(
                        root, data, domain, f"{index}/{count}", output / f"{domain}-{index}.json"
                    )
            imported = load(root, output)
            expected = expected_nodes()
            self.assertEqual(selection(local, "src/example.py", 2, 2), expected)
            self.assertEqual(selection(imported, "src/example.py", 2, 2), expected)
            mutants, _ = candidates("src/example.py", (root / "src/example.py").read_bytes())
            args = SimpleNamespace(timeout=30, workers=1)
            results = [schedule(root, mutants, mapping, args) for mapping in (local, imported)]
            outcomes = [verdict_rows(rows) for rows in results]
            self.assertEqual(outcomes[0], outcomes[1])
            self.assertEqual(
                outcomes[0], [("KILLED", "tests/test_value.py::test_1", "assertion")] * 3
            )
            invoked = cli(root, "--paths", "src/example.py", "--coverage-dir", str(output))
            self.assertEqual(invoked.returncode, 0, invoked.stdout + invoked.stderr)
            self.assertEqual(verdict_rows(cli_mutants(invoked)), outcomes[0])

    def test_fragment_membership_and_corruption_fail_before_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            repository(root)
            fragments(root, root / "coverage")
            path = root / "coverage/unit-1.json"
            original = path.read_text()
            for content in ("{", "[]", "null", original.replace('"version": 1', '"version": true')):
                with self.subTest(content=content[:20]):
                    path.write_text(content)
                    result = cli(
                        root,
                        "--base",
                        "HEAD",
                        "--head",
                        "HEAD",
                        "--coverage-dir",
                        str(root / "coverage"),
                    )
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertEqual(json.loads(result.stdout)["outcome"], "INFRA")
            path.write_text(original)
            path.rename(root / "missing.json")
            with self.assertRaisesRegex(ValueError, "Missing coverage shards"):
                load(root, root / "coverage")
            path.write_text(original)
            (root / "coverage/duplicate.json").write_text(original)
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                load(root, root / "coverage")

    def test_complete_domain_fragments_merge_routes_without_recomputing_a_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            repository(root)
            fragments(root, root / "coverage")
            mapping = load(root, root / "coverage")
            cli_output = root / "exported.json"
            exported = coverage_command(
                "export",
                "unit",
                "--root",
                str(root),
                "--data",
                str(root / ".coverage-unit-1"),
                "--shard",
                "1/4",
                "--output",
                str(cli_output),
            )
            self.assertTrue(cli_output.is_file(), exported.stdout + exported.stderr)
            self.assertEqual(exported.returncode, 0, exported.stdout + exported.stderr)
            self.assertEqual(
                json.loads(cli_output.read_text()),
                json.loads((root / "coverage/unit-1.json").read_text()),
            )
            self.assertEqual(
                selection(mapping, "src/example.py", 2, 2),
                {
                    "unit": ["tests/test_example.py::test_value"],
                    "selftest": ["selftests/test_harness.py::test_value"],
                    "fixture": ["tests/test_contract.py::test_value"],
                },
            )
            # An empty catalogue still validates the explicit import, then exits without baselines.
            result = cli(
                root, "--base", "HEAD", "--head", "HEAD", "--coverage-dir", str(root / "coverage")
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(json.loads(result.stdout)["outcome"], "EMPTY")

    def test_invalid_fragment_contracts_are_infrastructure_not_silent_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            repository(root)
            fragments(root, root / "coverage")
            path = root / "coverage/unit-1.json"
            original = json.loads(path.read_text())
            invalid = [
                {"version": 2},
                {"sha": "other"},
                {"inputs": "other"},
                {"domain": []},
                {"domain": "unknown"},
                {"shard": "8/4"},
                {"shard": []},
                {"mapping": {}},
                {"mapping": ["not a mapping"]},
                {"extra": "unexpected"},
                {"mapping": {"../outside.py": {"2": ["tests/t.py::test_x|run"]}}},
                {"mapping": {"/absolute.py": {"2": ["tests/t.py::test_x|run"]}}},
                {"mapping": {"src//example.py": {"2": ["tests/t.py::test_x|run"]}}},
                {"mapping": {"src/example.py": ["not lines"]}},
                {"mapping": {"src/example.py": {"0": ["tests/t.py::test_x|run"]}}},
                {"mapping": {"src/example.py": {"not-a-line": ["tests/t.py::test_x|run"]}}},
                {"mapping": {"src/example.py": {"+2": ["tests/t.py::test_x|run"]}}},
                {"mapping": {"src/example.py": {"2": [3]}}},
                {"mapping": {"src/example.py": {"2": {"tests/t.py::test_x|run": True}}}},
                {"mapping": {"src/example.py": {"2": ["tests/t.py::test_x|bad"]}}},
                {"mapping": {"src/example.py": {"2": ["tests/t.py::test_x|invalid"]}}},
                {
                    "mapping": {
                        "src/example.py": {
                            "2": ["tests/t.py::test_x|run", "tests/t.py::test_x|invalid"]
                        }
                    }
                },
                {"mapping": {"src/example.py": {"2": ["tests/../t.py::test_x|run"]}}},
                {"mapping": {"src/example.py": {"2": ["selftests/t.py::test_x|run"]}}},
                {"mapping": {"src/example.py": {"2": [""]}}},
            ]
            for change in invalid:
                with self.subTest(change=change):
                    path.write_text(json.dumps(original | deepcopy(change)))
                    result = cli(
                        root,
                        "--base",
                        "HEAD",
                        "--head",
                        "HEAD",
                        "--coverage-dir",
                        str(root / "coverage"),
                    )
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertEqual(json.loads(result.stdout)["outcome"], "INFRA")
            path.write_text(json.dumps(original))
            before = identity(root)
            (root / "src/example.py").write_text("def answer():\n    return False\n")
            self.assertNotEqual(identity(root), before)
            result = cli(
                root, "--base", "HEAD", "--head", "HEAD", "--coverage-dir", str(root / "coverage")
            )
            self.assertEqual(json.loads(result.stdout)["outcome"], "INFRA")

    def test_explicit_missing_coverage_is_infrastructure_even_with_no_changed_sites(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project(root, "def answer():\n    return True\n")
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)  # noqa: S607
            result = cli(root, "--paths", "README.md", "--coverage-dir", str(root / "absent"))

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            rows = [json.loads(line) for line in result.stdout.splitlines()]
            self.assertEqual([row["outcome"] for row in rows], ["INFRA"])
            self.assertIn("coverage", rows[0]["message"].lower())
            self.assertNotIn("Baseline unit", rows[0]["message"])

    def test_coverage_command_missing_database_cannot_export_success(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = coverage_command(
                "export",
                "unit",
                "--root",
                str(root),
                "--data",
                str(root / "absent"),
                "--shard",
                "1/4",
                "--output",
                str(root / "piece.json"),
            )
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertEqual(json.loads(result.stdout)["outcome"], "INFRA")
            self.assertFalse((root / "piece.json").exists())
