"""Physical bounds are independent of statement count, complexity and report format."""

import io
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import indent
from unittest.mock import patch

import check_complexity

CRAFT = "acceptance/src/nci_sip_acceptance/craft.py"
CONTENT = "src/nci_sip_mcp/content.py"


def definition(lines):
    return (
        'def target(\n):\n    """Span witness."""\n    # Count this line and the blanks.\n'
        + "\n" * (lines - 7)
        + "    return (\n        1\n    )\n"
    )


class PhysicalLengthGateTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))

    def write(self, name, source):
        path = Path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(source.encode("utf-8"))

    def gate(self, *paths):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            code = check_complexity.main(list(paths))
        return code, output.getvalue()

    def healthy_scope(self):
        for root in ("src", "scripts", "tests", "acceptance/src", "test_support"):
            self.write(f"{root}/healthy.py", "pass\n")

    def test_module_caps_include_physical_padding_and_match_exact_paths(self):
        for path, cap in (
            ("src/example.py", 1200),
            ("scripts/deep/other.py", 1200),
            ("acceptance/src/other/craft.py", 1200),
            ("src/other/content.py", 1200),
            (CRAFT, 1763),
            (CONTENT, 1323),
        ):
            with self.subTest(path=path):
                self.write(path, "# padded module\n" + "\n" * (cap - 1))
                self.assertEqual(self.gate(path), (0, ""))
                self.write(path, "# padded module\n" + "\n" * (cap - 1) + "# unterminated")
                code, report = self.gate(path)
                self.assertEqual(code, 1, report)
                self.assertIn(
                    f"{path}: module has {cap + 1} physical lines (limit {cap})\n", report
                )

    def test_function_span_includes_multiline_syntax_but_not_decorators_or_trailing_comments(self):
        path = "src/span.py"
        for ending in ("\n", "\r\n", "\r"):
            with self.subTest(ending=ending):
                clean = ("@decorator\n" + definition(130) + "# trailing comment").replace(
                    "\n", ending
                )
                self.write(path, clean)
                self.assertEqual(self.gate(path), (0, ""))
                self.write(path, definition(131).rstrip("\n").replace("\n", ending))
                code, report = self.gate(path)
                self.assertEqual(code, 1, report)
                self.assertIn(f"{path}:1: target has 131 physical lines (limit 130)\n", report)

    def test_all_definition_shapes_report_their_own_names(self):
        path = "scripts/shapes.py"
        for prefix, indentation, name in (
            ("async ", "", "target"),
            ("def outer():\n", "    ", "outer.target"),
            ("class Outer:\n", "    ", "Outer.target"),
            ("class Outer:\n    class Inner:\n", "        ", "Outer.Inner.target"),
            ("def outer():\n    class Local:\n", "        ", "outer.Local.target"),
        ):
            with self.subTest(name=name):
                self.write(path, prefix + indent(definition(131), indentation))
                code, report = self.gate(path)
                self.assertEqual(code, 1, report)
                line = prefix.count("\n") + 1
                self.assertIn(f"{path}:{line}: {name} has 131 physical lines (limit 130)\n", report)

    def test_exception_modules_do_not_waive_function_length_or_complexity(self):
        for path in (CRAFT, CONTENT):
            with self.subTest(path=path):
                self.write(
                    path,
                    definition(131)
                    + "\ndef branchy(x):\n"
                    + "    return x and "
                    + " and ".join(["x"] * 7)
                    + "\n",
                )
                code, report = self.gate(path)
                self.assertEqual(code, 1, report)
                self.assertIn(f"{path}:1: target has 131 physical lines (limit 130)\n", report)
                self.assertIn(f"{path}:133: branchy has complexity 8\n", report)
                self.assertNotIn("module has", report)

    def test_default_length_roots_are_checked_but_tests_and_support_retain_only_complexity(self):
        self.healthy_scope()
        unmeasured = ("tests/long_test.py", "test_support/long_helper.py")
        for outside in unmeasured:
            self.write(outside, definition(131) + "\n" * 1200)
        self.assertEqual(self.gate(), (0, ""))
        for path in ("src/long.py", "scripts/deep/long.py", "acceptance/src/long.py"):
            self.write(path, "# padded module\n" * 1201)
        for outside in unmeasured:
            self.write(outside, "def branchy(x):\n    return " + " and ".join(["x"] * 8) + "\n")
        code, report = self.gate()
        self.assertEqual(code, 1, report)
        for path in ("src/long.py", "scripts/deep/long.py", "acceptance/src/long.py"):
            self.assertIn(f"{path}: module has 1201 physical lines (limit 1200)\n", report)
        for outside in unmeasured:
            self.assertIn(f"{outside}:1: branchy has complexity 8\n", report)

    def test_default_scan_rejects_empty_scope_even_with_other_roots_populated(self):
        for root in ("src", "scripts", "tests", "acceptance/src", "test_support"):
            Path(root).mkdir(parents=True)
        code, report = self.gate()
        self.assertNotEqual(code, 0, report)
        self.assertIn("src: no Python files", report)
        self.healthy_scope()
        Path("acceptance/src/healthy.py").unlink()
        self.write("acceptance/tests/healthy.py", "pass\n")
        code, report = self.gate()
        self.assertNotEqual(code, 0, report)
        self.assertIn("acceptance/src: no Python files", report)

    def test_scan_refuses_unparseable_source_and_reports_its_path(self):
        self.write("src/malformed.py", "def missing_colon()\n    pass\n")
        code, report = self.gate("src/malformed.py")
        self.assertNotEqual(code, 0, report)
        self.assertIn("src/malformed.py", report)
        self.assertIn("expected ':'", report)

    def test_explicit_scan_cannot_succeed_on_empty_or_missing_input(self):
        Path("src").mkdir()
        for path, diagnostic in (
            ("src", "No Python files in the requested scope"),
            ("src/missing.py", "src/missing.py"),
        ):
            with self.subTest(path=path):
                code, report = self.gate(path)
                self.assertNotEqual(code, 0, report)
                self.assertIn(diagnostic, report)

    def test_traversal_error_cannot_hide_a_file(self):
        self.healthy_scope()
        error = PermissionError(13, "cannot enumerate", "src/blocked")
        walk = Path.walk

        def blocked(path, *, on_error=None):
            if path == Path("src") and on_error is not None:
                on_error(error)
            return walk(path, on_error=on_error)

        with patch.object(Path, "walk", blocked):
            code, report = self.gate()
        self.assertNotEqual(code, 0, report)
        self.assertIn("src/blocked", report)
        self.assertIn("cannot enumerate", report)
