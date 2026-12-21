"""Changed-test identities are independent of coverage and the native catalogue."""

import tempfile
import unittest
from pathlib import Path

from scripts.validation.advisory_scope import changed_tests, git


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
    def test_definitions_and_shared_setup_select_only_their_owning_test_identities(self):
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
