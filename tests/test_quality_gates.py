"""The project gates in scripts/validation report what they are meant to, and nothing else."""

import io
import json
import re
import subprocess
import sys
import tempfile
import textwrap
import tokenize
import tomllib
import unittest
from contextlib import chdir, redirect_stdout
from pathlib import Path

import check_complexity
import check_test_quality


class GateTestCase(unittest.TestCase):
    def write(self, source, name="module.py"):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source), encoding="utf-8")
        return path


class CollectionConcatGateTest(unittest.TestCase):
    def lint(self, source, filename):
        return subprocess.run(  # noqa: S603 - locked Ruff with tracked config and stdin-only input
            [
                sys.executable,
                "-m",
                "ruff",
                "check",
                "--config",
                str(Path(__file__).resolve().parents[1] / "pyproject.toml"),
                "--stdin-filename",
                filename,
                "--output-format",
                "json",
                "-",
            ],
            input=source,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )

    def test_collection_concatenation_requires_explicit_grouping(self):
        source = 'values = [\n    "first"\n    "second",\n]\n'
        source += 'pair = (\n    "first"\n    "second",\n)\n'
        source += 'unique = {\n    "first"\n    "second",\n}\n'
        for filename in (
            "src/collection.py",
            "scripts/collection.py",
            "acceptance/selftests/test_x.py",
        ):
            with self.subTest(filename=filename):
                result = self.lint(source, filename)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(
                    [(row["code"], row["location"]["row"]) for row in json.loads(result.stdout)],
                    [("ISC004", 2), ("ISC004", 6), ("ISC004", 10)],
                )
                allowed = self.lint(
                    source.replace('"first"\n    "second"', '("first" "second")'), filename
                )
                self.assertEqual((allowed.returncode, json.loads(allowed.stdout)), (0, []))


class AnalysisPolicyTest(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]
    NOQA = re.compile(
        r"#\s*(?:(?:ruff|flake8)\s*:\s*)?noqa\b(?:\s*:\s*([A-Z]+\d*(?:[,\s]+[A-Z]+\d*)*))?",
        re.IGNORECASE | re.ASCII,
    )

    def setUp(self):
        self.tools = tomllib.loads((self.ROOT / "pyproject.toml").read_text(encoding="utf-8"))[
            "tool"
        ]

    def test_import_rules_declare_exact_banned_targets(self):
        lint = self.tools["ruff"]["lint"]
        self.assertEqual(lint.get("extend-select", []), ["TID251", "TID253"])
        self.assertEqual(
            lint["flake8-tidy-imports"],
            {
                "banned-module-level-imports": ["mcp", "numpy", "sentence_transformers"],
                "banned-api": {
                    "terminology_semantic_index": {
                        "msg": "The pinned index is not used until the import cutover."
                    },
                },
            },
        )
        nested = tomllib.loads(
            (self.ROOT / "src/ncit_index/.ruff.toml").read_text(encoding="utf-8")
        )
        self.assertEqual(
            nested,
            {
                "extend": "../../pyproject.toml",
                "lint": {
                    "flake8-tidy-imports": {
                        "banned-api": {
                            "terminology_semantic_index": lint["flake8-tidy-imports"]["banned-api"][
                                "terminology_semantic_index"
                            ],
                            "mcp": {"msg": "The standalone index must not depend on MCP."},
                            "nci_sip_mcp": {
                                "msg": "The standalone index must not depend on the server."
                            },
                        }
                    }
                },
            },
        )

    def test_terminology_package_cannot_be_imported_before_cutover(self):
        for filename in (
            "src/nci_sip_mcp/tools.py",
            "src/ncit_index/tools.py",
            "acceptance/src/nci_sip_acceptance/tools.py",
            "scripts/tools.py",
            "tests/tools.py",
        ):
            with self.subTest(filename=filename):
                result = subprocess.run(  # noqa: S603 - real Ruff on stdin with repository config
                    [
                        sys.executable,
                        "-m",
                        "ruff",
                        "check",
                        "--select",
                        "TID251",
                        "--stdin-filename",
                        filename,
                        "--output-format",
                        "json",
                        "-",
                    ],
                    cwd=self.ROOT,
                    input="import terminology_semantic_index\nimport mcp\nimport nci_sip_mcp\n",
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=30,
                )
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                count = 3 if filename.startswith("src/ncit_index/") else 1
                self.assertEqual(
                    [row["code"] for row in json.loads(result.stdout)], ["TID251"] * count
                )

    def test_runtime_import_ban_applies_only_to_shipped_python(self):
        path = self.ROOT / "ruff-runtime.toml"
        self.assertTrue(path.is_file(), "Shipped Python needs a separate TID251 configuration")
        self.assertEqual(
            tomllib.loads(path.read_text(encoding="utf-8")),
            {
                "target-version": "py314",
                "force-exclude": True,
                "include": [
                    "src/**/*.{py,pyi}",
                    "scripts/**/*.{py,pyi}",
                ],
                "extend-exclude": [
                    "scripts/acceptance_http.py",
                    "scripts/assisted_evaluation.py",
                    "scripts/benchmark.py",
                    "scripts/benchmark_report.py",
                    "scripts/evidence_acceptance.py",
                    "scripts/inventory_records.py",
                    "scripts/operator_inventory.py",
                    "scripts/operator_worker.py",
                    "scripts/portal_views.py",
                    "scripts/upstream_requirements.py",
                ],
                "lint": {
                    "select": ["TID251"],
                    "flake8-tidy-imports": {
                        "banned-api": {
                            "acceptance": {"msg": "Runtime code must not import acceptance."},
                            "nci_sip_acceptance": {
                                "msg": "Runtime code must not import acceptance."
                            },
                            "test_support": {"msg": "Runtime code must not import test_support."},
                        },
                    },
                },
            },
        )
        scripts = self.tools["pdm"]["scripts"]
        self.assertEqual(
            scripts.get("runtime-imports"), "ruff check --no-cache --config ruff-runtime.toml ."
        )
        self.assertEqual(
            scripts["lint"], {"composite": ["ruff check .", "runtime-imports", "basedpyright"]}
        )

    @staticmethod
    def covers_import_rule(directive: re.Match[str]) -> bool:
        # A specific directive for an unrelated rule does not hide an import finding.
        if not directive[1]:
            return True
        return any(
            code == "ALL" or "TID251".startswith(code) or "TID253".startswith(code)
            for code in re.findall(r"[A-Z]+\d*", directive[1].upper())
        )

    def test_import_suppressions_are_limited_to_five_adapter_lines(self):
        exceptions = [
            (path.relative_to(self.ROOT).as_posix(), token.line.strip())
            for path in sorted((self.ROOT / "src").rglob("*.py*"))
            if path.suffix in {".py", ".pyi"}
            for token in tokenize.tokenize(io.BytesIO(path.read_bytes()).readline)
            if token.type == tokenize.COMMENT
            and any(self.covers_import_rule(match) for match in self.NOQA.finditer(token.string))
        ]
        auth = "src/nci_sip_mcp/http_auth.py"
        permissions = "src/nci_sip_mcp/server_permissions.py"
        marker = "  # noqa: TID253"
        self.assertEqual(
            exceptions,
            [
                (
                    auth,
                    "from mcp.server.auth.middleware.auth_context import get_access_token" + marker,
                ),
                (auth, "from mcp.server.auth.provider import AccessToken, TokenVerifier" + marker),
                (auth, "from mcp.server.auth.settings import AuthSettings" + marker),
                (permissions, "from mcp.shared.exceptions import MCPError" + marker),
                (permissions, "from mcp.types import CallToolResult, TextContent" + marker),
            ],
        )

    def test_dead_code_checks_all_project_roots_at_the_existing_confidence(self):
        vulture = self.tools["vulture"]
        self.assertEqual(
            vulture["paths"], ["src", "tests", "scripts", "acceptance", "test_support"]
        )
        self.assertEqual(vulture["min_confidence"], 60)


class ComplexityGateTest(GateTestCase):
    BRANCHY = """
        def tangled(value):
            if value == 1: return 1
            if value == 2: return 2
            if value == 3: return 3
            if value == 4: return 4
            if value == 5: return 5
            if value == 6: return 6
            {last}
            return 0
        """

    def test_complexity_eight_is_reported_with_its_location(self):
        path = self.write(self.BRANCHY.format(last="if value == 7: return 7"))

        self.assertEqual(check_complexity.violations(path), [f"{path}:2: tangled has complexity 8"])

    def test_complexity_seven_passes(self):
        self.assertEqual(check_complexity.violations(self.write(self.BRANCHY.format(last=""))), [])

    def test_assertions_are_not_counted(self):
        path = self.write(self.BRANCHY.format(last="assert value != 7"))

        self.assertEqual(check_complexity.violations(path), [])

    def test_boolean_operators_and_comprehensions_count(self):
        path = self.write(
            """
            def dense(a, b, c, d, items):
                return [item for item in items if item and a or b and c or d and item > 1]
            """
        )

        self.assertEqual(check_complexity.violations(path), [f"{path}:2: dense has complexity 8"])

    def test_a_method_is_reported_under_its_class_and_the_class_is_not(self):
        source = self.BRANCHY.format(last="if value == 7: return 7").replace(
            "def tangled(", "def m(self, "
        )
        path = self.write("class Thing:\n" + textwrap.indent(textwrap.dedent(source), "    "))

        self.assertEqual(check_complexity.violations(path), [f"{path}:3: Thing.m has complexity 8"])

    def test_a_function_is_checked_wherever_it_is_defined(self):
        tangled = textwrap.dedent(self.BRANCHY.format(last="if value == 7: return 7")).strip()
        places = (
            ("outer.tangled", "def outer():\n{}"),
            ("A.m.tangled", "class A:\n    def m(self):\n{}"),
            ("A.B.tangled", "class A:\n    class B:\n{}"),
            ("outer.Local.tangled", "def outer():\n    class Local:\n{}"),
            ("outer.tangled", "def outer():\n    if True:\n{}"),
            ("tangled", "async {}"),
        )
        for name, place in places:
            with self.subTest(place):
                depth = place.count("\n") * 4
                path = self.write(place.format(textwrap.indent(tangled, " " * depth)))

                (violation,) = check_complexity.violations(path)

                self.assertTrue(violation.endswith(f": {name} has complexity 8"), violation)

    def test_exit_code_and_report_for_files_and_for_directories_at_every_depth(self):
        clean = self.write("def simple():\n    return 1\n", "clean.py")
        tangled = self.write(self.BRANCHY.format(last="if value == 7: return 7"), "a/b/module.py")
        output = io.StringIO()

        with redirect_stdout(output):
            codes = (
                check_complexity.main([str(clean)]),
                check_complexity.main([str(tangled)]),
                check_complexity.main([str(tangled.parent.parent.parent)]),
            )

        self.assertEqual(codes, (0, 1, 1))
        self.assertEqual(output.getvalue().count("tangled has complexity 8"), 2)

    def test_without_arguments_reports_complexity_in_every_project_root(self):
        roots = ("src", "scripts", "tests", "acceptance", "test_support")
        scratch = self.write("").parent
        source = textwrap.dedent(self.BRANCHY.format(last="if value == 7: return 7"))
        for root in roots:
            path = scratch / root / "nested" / "module.py"
            path.parent.mkdir(parents=True)
            path.write_text(source, encoding="utf-8")
        acceptance_source = scratch / "acceptance/src"
        acceptance_source.mkdir()
        (acceptance_source / "clean.py").write_text("pass\n", encoding="utf-8")

        output = io.StringIO()
        with chdir(scratch), redirect_stdout(output):
            code = check_complexity.main([])

        self.assertEqual(code, 1)
        self.assertEqual(
            output.getvalue().splitlines()[1:-1],
            [f"{root}/nested/module.py:2: tangled has complexity 8" for root in roots],
        )


class TestQualityGateTest(GateTestCase):
    def findings(self, body, docstring="Tests of the thing."):
        source = f'"""{docstring}"""\n\n\ndef test_it(self, mock=None):\n'
        path = self.write(source + textwrap.indent(textwrap.dedent(body), "    "), "test_it.py")
        return [finding.split(": ", 1)[1] for finding in check_test_quality.findings(path)]

    def test_assertions_on_behaviour_pass(self):
        for body in (
            "assert compute() == 2",
            "self.assertEqual(compute(), 2)",
            "with self.assertRaises(ValueError):\n    compute()",
            "self.fail('unreachable')",
            "with pytest.raises(ValueError):\n    compute()",
            "assert_valid(compute())",
            "self._assert_valid(compute())",
            "self.assertEqual(compute(), 2)\nmock.assert_called_once_with(1)",
        ):
            with self.subTest(body):
                self.assertEqual(self.findings(body), [])

    def test_a_test_without_an_assertion_is_rejected(self):
        self.assertEqual(self.findings("compute()"), ["test_it asserts nothing"])

    def test_a_test_that_only_inspects_a_mock_is_rejected(self):
        for body in (
            "mock.assert_called_once_with(1)",
            "mock.assert_not_called()",
            "mock.assert_has_calls([])",
            "mock.assert_has_awaits([])",
            "mock.assert_any_call(1)",
            "mock.assert_any_await(1)",
            "mock.assert_awaited_once_with(1)",
            "mock.assert_not_awaited()",
            "self.assertEqual(mock.call_count, 2)",
            "self.assertEqual(mock.await_count, 2)",
            "self.assertEqual(len(mock.call_args_list), 2)",
            "self.assertEqual(mock.await_args, 2)",
            "self.assertEqual(len(mock.await_args_list), 2)",
            "self.assertEqual(mock.mock_calls, [])",
            "self.assertEqual(mock.method_calls, [])",
            "assert mock.called",
            "self.assertEqual(mock.call_args.kwargs['timeout'], 2)",
        ):
            with self.subTest(body):
                self.assertEqual(len(self.findings(body)), 1)
                self.assertIn("only asserts how a mock was used", self.findings(body)[0])

    def test_a_call_that_is_not_an_assertion_does_not_count(self):
        for body in (
            "subprocess.check_output(['true'])",
            "failures(compute())",
            "assertion_count(compute())",
        ):
            with self.subTest(body):
                self.assertEqual(self.findings(body), ["test_it asserts nothing"])

    def test_an_assertion_in_a_nested_definition_counts_only_when_the_definition_is_used(self):
        function = "def verify():\n    assert compute() == 2\n"
        fake = "class Fake:\n    def get(self, code):\n        assert code == 'C1'\n"
        unused = {
            "a function": function,
            "an async function": "async " + function,
            "a function whose name is reassigned": function + "verify = compute()",
            "a class": fake,
        }
        used = {
            "a function that is called": function + "verify()",
            "a function that is passed on": function + "run(verify)",
            "a function that a decorator registers": "@registry.register\n" + function,
            "a class that is instantiated": fake + "run(Fake())",
            "a lambda": "run(lambda: self.assertEqual(compute(), 2))",
        }
        for case, body in unused.items():
            with self.subTest(case):
                self.assertEqual(self.findings(body), ["test_it asserts nothing"])
        for case, body in used.items():
            with self.subTest(case):
                self.assertEqual(self.findings(body), [])

    def test_a_test_that_only_checks_callability_is_rejected(self):
        self.assertEqual(
            self.findings("assert callable(compute)"),
            [
                (
                    "test_it only asserts that something is callable; "
                    "assert the result or the effect as well"
                )
            ],
        )

    def test_mock_and_callability_assertions_together_are_both_named(self):
        (finding,) = self.findings("assert callable(compute)\nmock.assert_called_once()")

        self.assertIn("that something is callable and how a mock was used", finding)

    def test_a_helper_named_like_a_mock_assertion_is_an_assertion(self):
        for body in ("assert_has_keys(compute(), 'a')", "self.assert_any_hit(compute())"):
            with self.subTest(body):
                self.assertEqual(self.findings(body), [])

    def test_a_coverage_aim_in_the_module_docstring_is_rejected(self):
        for docstring in (
            "Improve coverage of the index.",
            "Tests to improve test coverage of index.py.",
            "Increasing coverage of the CLI.",
            "Improved coverage for server.py",
            "Raises the coverage of index.py.",
            "Boost code coverage.",
            "Bring the coverage to 95%.",
            "Tests added to reach 95% coverage.",
        ):
            with self.subTest(docstring):
                self.assertEqual(
                    self.findings("assert compute() == 2", docstring),
                    ["the module docstring states a coverage aim"],
                )

    def test_a_percentage_in_the_module_docstring_is_not_a_coverage_aim(self):
        docstring = "Scores are normalized to 100% of the best hit."

        self.assertEqual(self.findings("assert compute() == 2", docstring), [])

    def test_test_methods_and_async_tests_are_checked_and_located(self):
        path = self.write(
            """
            class ThingTest(unittest.TestCase):
                def test_method(self):
                    compute()

                async def test_async(self):
                    await compute()
            """,
            "test_methods.py",
        )

        self.assertEqual(
            check_test_quality.findings(path),
            [f"{path}:3: test_method asserts nothing", f"{path}:6: test_async asserts nothing"],
        )

    def test_helpers_are_not_tests(self):
        path = self.write("def helper():\n    return 1\n", "test_helpers.py")

        self.assertEqual(check_test_quality.findings(path), [])

    def test_selected_socket_ports_cannot_escape_a_released_listener(self):
        formatted_endpoints = {
            "return a concatenated endpoint": "'127.0.0.1:' + str(port)",
            "return a percent-formatted endpoint": "'127.0.0.1:%d' % port",
            "return a string conversion": "str(port)",
            "return a built-in format result": "format(port, 'd')",
            "return an unpacked port": "*[port],",
            "return a string conversion of an unpacked argument": "str(*(port,))",
            "return a string format result": "'127.0.0.1:{port}'.format(port=port)",
            "return a joined endpoint": "':'.join(('127.0.0.1', str(port)))",
        }
        cases = {
            **{
                case: (
                    (
                        "with socket.socket() as sock:\n"
                        "    port = sock.getsockname()[1]\n"
                        f"    return {expression}\n"
                    ),
                    6,
                )
                for case, expression in formatted_endpoints.items()
            },
            "return inside with": (
                (
                    "with socket.socket() as sock:\n"
                    "    sock.bind(('127.0.0.1', 0))\n"
                    "    return sock.getsockname()[1]\n"
                ),
                6,
            ),
            "return a selected port inside with": (
                (
                    "with socket.socket() as sock:\n"
                    "    port = sock.getsockname()[1]\n"
                    "    return port\n"
                ),
                6,
            ),
            "use after with": (
                (
                    "with socket.socket() as sock:\n"
                    "    port = sock.getsockname()[1]\n"
                    "launch(f'127.0.0.1:{port}')\n"
                ),
                6,
            ),
            "use after close": (
                "sock = socket.socket()\nport = sock.getsockname()[1]\nsock.close()\nreturn port\n",
                7,
            ),
            "yield while owned": (
                "with socket.socket() as sock:\n    yield sock.getsockname()[1]\n",
                None,
            ),
            "probe while owned": (
                (
                    "with socket.create_server(('127.0.0.1', 0)) as sock:\n"
                    "    port = sock.getsockname()[1]\n"
                    "    probe(port)\n"
                ),
                None,
            ),
            "consecutive owners reuse both names": (
                (
                    "with socket.socket() as sock:\n"
                    "    port = sock.getsockname()[1]\n"
                    "    probe(port)\n"
                    "with socket.socket() as sock:\n"
                    "    port = sock.getsockname()[1]\n"
                    "    probe(port)\n"
                ),
                None,
            ),
            "a tuple target rebinds the port": (
                (
                    "with socket.socket() as sock:\n"
                    "    port = sock.getsockname()[1]\n"
                    "with nullcontext((listener.getsockname()[1], listener)) as (port, owner):\n"
                    "    probe(port)\n"
                ),
                None,
            ),
            "a list target rebinds the port": (
                (
                    "with socket.socket() as sock:\n"
                    "    port = sock.getsockname()[1]\n"
                    "with nullcontext((listener.getsockname()[1], listener)) as [port, *owners]:\n"
                    "    probe(port)\n"
                ),
                None,
            ),
            "a manager uses the stale port before rebinding": (
                (
                    "with socket.socket() as sock:\n"
                    "    port = sock.getsockname()[1]\n"
                    "with nullcontext((port, listener)) as (port, owner):\n"
                    "    probe(port)\n"
                ),
                6,
            ),
            "an unpacked target leaves the prior port stale": (
                (
                    "with socket.socket() as sock:\n"
                    "    port = sock.getsockname()[1]\n"
                    "with nullcontext((listener.getsockname()[1], listener)) "
                    "as (other_port, owner):\n"
                    "    probe(port)\n"
                ),
                7,
            ),
            "a new socket does not refresh the old port": (
                (
                    "with socket.socket() as sock:\n"
                    "    port = sock.getsockname()[1]\n"
                    "with socket.socket() as sock:\n"
                    "    probe(port)\n"
                ),
                7,
            ),
            "return a boolean computed while owned": (
                (
                    "with socket.socket() as sock:\n"
                    "    port = sock.getsockname()[1]\n"
                    "    return port > 0\n"
                ),
                None,
            ),
            "return the result of an in-context probe": (
                (
                    "with socket.socket() as sock:\n"
                    "    port = sock.getsockname()[1]\n"
                    "    return probe(port)\n"
                ),
                None,
            ),
            "return an endpoint string inside with": (
                (
                    "with socket.socket() as sock:\n"
                    "    port = sock.getsockname()[1]\n"
                    "    return f'127.0.0.1:{port}'\n"
                ),
                6,
            ),
            "probe after close inside with": (
                (
                    "with socket.socket() as sock:\n"
                    "    port = sock.getsockname()[1]\n"
                    "    sock.close()\n"
                    "    probe(port)\n"
                ),
                7,
            ),
            "borrowed listener": ("return listener.getsockname()[1]\n", None),
            "check a recorded port after teardown": (
                (
                    "with socket.socket() as sock:\n"
                    "    port = sock.getsockname()[1]\n"
                    "    evidence = probe(port)\n"
                    "assert evidence['assigned_port'] == port\n"
                ),
                None,
            ),
            "probe in an assertion after teardown": (
                (
                    "with socket.socket() as sock:\n"
                    "    port = sock.getsockname()[1]\n"
                    "assert probe(port) == 'ready'\n"
                ),
                6,
            ),
            "mock with socket attributes": (
                "with fake.socket() as sock:\n    return sock.getsockname()[1]\n",
                None,
            ),
            "rebound port": (
                (
                    "with socket.socket() as sock:\n"
                    "    port = sock.getsockname()[1]\n"
                    "port = listener.getsockname()[1]\n"
                    "return port\n"
                ),
                None,
            ),
        }
        for case, (body, line) in cases.items():
            with self.subTest(case=case):
                source = "import socket\n\ndef helper(listener, fake):\n"
                path = self.write(source + textwrap.indent(body, "    "), "support.py")
                output = io.StringIO()
                with redirect_stdout(output):
                    code = check_test_quality.main([str(path)])
                expected = (
                    "Tests that cannot catch a regression:\n"
                    f"{path}:{line}: selected port escapes its socket; keep the listener owned\n"
                )
                self.assertEqual(
                    (code, output.getvalue()), (0, "") if line is None else (1, expected)
                )

    def test_exit_code_and_report(self):
        good = self.write("def test_a():\n    assert 1 + 1 == 2\n", "test_good.py")
        bad = self.write("def test_b():\n    pass\n", "test_bad.py")
        output = io.StringIO()

        with redirect_stdout(output):
            codes = (
                check_test_quality.main([str(good)]),
                check_test_quality.main([str(good), str(bad)]),
            )

        self.assertEqual(codes, (0, 1))
        self.assertIn(f"{bad}:1: test_b asserts nothing", output.getvalue())


if __name__ == "__main__":
    unittest.main()
