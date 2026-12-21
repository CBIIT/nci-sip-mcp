"""Local coverage and changed-test selection retain their execution contracts."""

import ast
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from coverage import CoverageData
from scripts.validation.mutation_gate import collect_union
from scripts.validation.mutation_run import environment
from scripts.validation.mutation_source import scope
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


FOLDERS = {"unit": "tests", "selftest": "acceptance/selftests", "fixture": "acceptance/tests"}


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
            env = environment(root, root / "tmp")
            env["COVERAGE_PROCESS_START"] = str(config)
            result = subprocess.run(  # noqa: S603 - real local coverage with owned fixture paths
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
                    "tests/test_nested.py",
                ],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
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


class ChangedTestCatalogueTest(unittest.TestCase):
    def select(self, root, base, mapping):
        changed = changed_tests(root, base, "HEAD")
        return collect_union(root, scope(root, [], base, "HEAD"), mapping, changed)

    def assert_site_count(self, root, base, mapping, count):
        mutants, _ = self.select(root, base, mapping)
        self.assertEqual(len(mutants), count)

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
                mapping = {
                    "unit": {
                        "src/example.py": {
                            "2": [f"{path.relative_to(root)}::test_changed|run"],
                            "6": ["tests/test_example.py::test_untouched|run"],
                        }
                    }
                }

                self.assert_site_count(root, base, mapping, 3)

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
            mapping = {
                "unit": {
                    "src/example.py": {
                        "2": ["tests/test_example.py::test_changed|run"],
                        "6": ["tests/test_example.py::test_untouched|run"],
                        "10": ["tests/test_example.py::test_changed|run"],
                    }
                }
            }

            self.assert_site_count(root, base, mapping, 6)

    def test_test_only_diagnostics_exclude_unchanged_test_files(self):
        # Given coverage from changed and unchanged tests in separate production files,
        # when selecting test-only work, then diagnostics stay in the changed scope.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            scope_project(root)
            (root / "src/untouched.py").write_text("def answer():\n    return True\n")
            base = scope_commit(root)
            (root / "tests/test_example.py").write_text(
                SCOPE_TESTS.replace("example.answer()", "example.answer() is True")
            )
            scope_commit(root)
            mapping = {
                "unit": {
                    "src/example.py": {"2": ["tests/test_example.py::test_changed|run"]},
                    "src/untouched.py": {"2": ["tests/test_example.py::test_untouched|run"]},
                }
            }

            _, diagnostics = self.select(root, base, mapping)

            self.assertEqual(
                diagnostics,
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
                mapping = {
                    "unit": {
                        name: {"2": ["tests/test_example.py::test_changed|run"]} for name in names
                    }
                }

                self.assert_site_count(root, base, mapping, 3)

    def test_class_and_parameter_nodes_keep_their_repository_domain_identity(self):
        # Given matching class/method names in all domains, when one changes, then domain
        # prefixes and parameter suffixes identify only that test's production coverage.
        for domain, folder in FOLDERS.items():
            with self.subTest(domain=domain), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                base = scope_domain_project(root)
                path = root / folder / "test_scope.py"
                changed = SCOPE_UNIT_CLASS.replace(
                    "assertTrue(example.answer())", "assertIs(example.answer(), True)"
                )
                if domain != "unit":
                    changed = SCOPE_PARAMETER_CLASS.replace("[True]", "[True, False]")
                path.write_text(changed)
                scope_commit(root)
                mapping = scope_domain_mapping(domain)

                self.assert_site_count(root, base, mapping, 3)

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
            mapping = {
                "unit": {"src/example.py": {"2": ["tests/test_example.py::test_changed|run"]}}
            }

            self.assert_site_count(root, base, mapping, 3)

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
            mapping = {
                "unit": {
                    "src/example.py": {
                        "2": ["tests/test_example.py::test_changed|run"],
                        "6": ["tests/test_removed.py::test_survivor|run"],
                    }
                }
            }

            self.assert_site_count(root, base, mapping, 3)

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
            mapping = {
                "unit": {"src/example.py": {"4": ["tests/test_example.py::test_changed|run"]}}
            }

            self.assert_site_count(root, base, mapping, 4)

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
                mapping = {
                    "unit": {
                        "src/example.py": {
                            "2": ["tests/test_shared.py::test_answer|run"],
                            "6": ["tests/test_shared.py::test_unrelated|run"],
                        }
                    }
                }

                self.assert_site_count(root, base, mapping, 10)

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
            mapping = {
                "unit": {
                    "src/example.py": {
                        "2": ["tests/test_isolated.py::test_added|run"],
                        "6": ["tests/test_isolated.py::test_legacy|run"],
                    }
                }
            }

            self.assert_site_count(root, base, mapping, 3)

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
            mapping = {
                "unit": {
                    "src/example.py": {
                        "2": ["tests/test_namespace.py::test_added|run"],
                        "6": ["tests/test_namespace.py::test_legacy|run"],
                    }
                }
            }
            self.assert_site_count(root, base, mapping, 3)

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
                mapping = {
                    "unit": {
                        "src/example.py": {
                            "2": ["tests/test_hooks.py::test_answer|run"],
                            "6": ["tests/test_hooks.py::test_other|run"],
                        }
                    }
                }
                self.assert_site_count(root, base, mapping, 10)


class MutationCoverageCliTest(unittest.TestCase):
    def test_retired_coverage_dir_is_rejected_before_baseline_or_catalogue(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = cli(root, "--paths", "README.md", "--coverage-dir", str(root / "absent"))

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("unrecognized arguments: --coverage-dir ", result.stderr)
            self.assertEqual(result.stdout, "")
