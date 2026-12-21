"""Changed-test identities are independent of coverage and the native catalogue."""

import tempfile
import unittest
from pathlib import Path

from coverage import CoverageData
from scripts.validation.advisory_scope import Hunk, changed_tests, git, hunks
from scripts.validation.mutation_advisory import TEST_CONTEXT, covered_functions


def changed_nodes(root, file, before, after):
    git(root, "init", "-q")
    git(root, "config", "user.name", "Advisory fixture")
    git(root, "config", "user.email", "advisory-fixture@example.invalid")
    path = root / file
    path.parent.mkdir(parents=True, exist_ok=True)
    refs = []
    for text in (before, after):
        path.write_text(text)
        git(root, "add", file)
        git(root, "-c", "commit.gpgsign=false", "commit", "-qm", "selector fixture")
        refs.append(git(root, "rev-parse", "HEAD").strip())
    return changed_tests(root, *refs)


class ChangedTestIdentityTest(unittest.TestCase):
    def test_removed_tests_and_assertions_keep_precise_identities_in_named_files(self):
        before = (
            "def test_changed():\n    assert True\n    assert 1\n\n"
            "def test_removed():\n    assert True\n\n"
            "def test_neighbor():\n    assert True\n"
        )
        after = before.replace("    assert 1\n", "").replace(
            "def test_removed():\n    assert True\n\n", ""
        )
        for file in (
            "tests/test_scope.py",
            "tests/test café.py",
            "acceptance/selftests/test_scope.py",
        ):
            with self.subTest(file=file), tempfile.TemporaryDirectory() as directory:
                self.assertEqual(
                    changed_nodes(Path(directory), file, before, after), {f"{file}::test_changed"}
                )

    def test_definitions_and_shared_setup_select_only_their_owning_test_identities(self):
        before = (
            "import unittest\ndef test_global():\n    assert True\n"
            "class A(unittest.TestCase):\n    def setUp(self):\n        self.expected = 1\n"
            "    def test_one(self):\n        assert self.expected == 1\n"
            "class B(unittest.TestCase):\n    def test_two(self):\n        assert True\n"
            "class Support:\n    value = 1\n"
            "EXPECTED = True\ndef expected():\n    return EXPECTED\n"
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
            (
                "tests/test_identity.py",
                before,
                before.replace("EXPECTED = True", "EXPECTED = False"),
                all_nodes,
            ),
            (
                "tests/test_identity.py",
                before,
                before.replace("return EXPECTED", "return not EXPECTED"),
                all_nodes,
            ),
        )
        for file, original, updated, expected in cases:
            with (
                self.subTest(file=file, expected=expected),
                tempfile.TemporaryDirectory() as directory,
            ):
                self.assertEqual(
                    changed_nodes(Path(directory), file, original, updated),
                    {f"{file}::{node}" for node in expected},
                )

    def test_only_safe_new_bindings_are_isolated_from_surviving_tests(self):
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
            *(
                (f"def {hook}(*args):\n    pass\n", True)
                for hook in (
                    "setup_module",
                    "teardown_module",
                    "setup_function",
                    "teardown_function",
                    "setUpModule",
                    "tearDownModule",
                )
            ),
            ("class Helper:\n    value = 1\n", True),
        )
        file = "tests/test_bindings.py"
        for addition, shared in cases:
            with self.subTest(addition=addition), tempfile.TemporaryDirectory() as directory:
                expected = {f"{file}::test_one", f"{file}::test_two"} if shared else set()
                self.assertEqual(
                    changed_nodes(Path(directory), file, before, addition + before), expected
                )

    def test_wildcard_exports_cannot_make_a_shadowing_binding_isolated(self):
        file = "tests/test_wildcard.py"
        before = "from math import *\ndef test_value():\n    assert tau > 0\n"
        after = "from math import *\ntau = -1\ndef test_value():\n    assert tau > 0\n"
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(
                changed_nodes(Path(directory), file, before, after), {f"{file}::test_value"}
            )


class AdvisoryCoverageScopeTest(unittest.TestCase):
    def test_covered_python_excludes_nonproduction_paths_inside_src(self):
        cases = (
            ("src/package/production.py", True),
            ("src/package/tests/support.py", False),
            ("src/package/selftests/support.py", False),
            ("src/package/generated/output.py", False),
            ("src/package/__pycache__/cached.py", False),
            ("src/package/test_support.py", False),
        )
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            for name, selected in cases:
                with self.subTest(path=name):
                    source = project / name
                    source.parent.mkdir(parents=True, exist_ok=True)
                    source.write_text("def measured():\n    return True\n")
                    receipt = project / (source.parent.name + "-" + source.stem + ".sqlite")
                    data = CoverageData(basename=str(receipt))
                    data.set_context(TEST_CONTEXT)
                    data.add_lines({str(source): {2}})
                    data.write()
                    self.assertEqual(
                        covered_functions(project, receipt),
                        {name: ["measured"]} if selected else {},
                    )


class AdvisoryHunkTest(unittest.TestCase):
    def test_hunk_body_boundaries_preserve_the_owner_and_next_hunk(self):
        file = "tests/test_example.py"
        cases = (
            ("@@ -2 +2 @@\n-same\n+same\n", [Hunk(file, 2, 1, ("same",), ("same",))]),
            (
                "@@ -1 +1 @@\n-old\x0cx\n+new\x0cx\n@@ -5 +5 @@\n-x\n+y\n",
                [Hunk(file, 1, 1, ("old\x0cx",), ("new\x0cx",)), Hunk(file, 5, 1, ("x",), ("y",))],
            ),
            (
                (
                    "@@ -1,2 +1,2 @@\n-a\n-b\n\\ No newline at end of file\n"
                    "+x\n+++ b/tests/test_other.py\n\\ No newline at end of file\n"
                    "@@ -9 +9 @@\n-p\n+q\n"
                ),
                [
                    Hunk(file, 1, 2, ("a", "b"), ("x", "++ b/tests/test_other.py")),
                    Hunk(file, 9, 1, ("p",), ("q",)),
                ],
            ),
            (
                "@@ -1 +1 @@\n-a\n+b\x0c@@ -9 +9 @@\n",
                [Hunk(file, 1, 1, ("a",), ("b\x0c@@ -9 +9 @@",))],
            ),
        )
        for patch, expected in cases:
            with self.subTest(patch=patch):
                self.assertEqual(list(hunks(f"+++ b/{file}\n{patch}")), expected)

    def test_malformed_or_quoted_ownerless_hunks_are_not_silently_admitted(self):
        for header, hunk, error in (
            ("diff --git a/x b/x", "@@ -1 +1 @@", "Hunk without a file name"),
            ('+++ "b/tests/test\\tcase.py"', "@@ -1 +1 @@", "Hunk without a file name"),
            ("+++ b/tests/test_case.py", "@@ -x @@", "Unparseable hunk header"),
        ):
            with self.subTest(header=header, hunk=hunk), self.assertRaisesRegex(ValueError, error):
                list(hunks(f"{header}\n{hunk}\n-a\n+b\n"))
