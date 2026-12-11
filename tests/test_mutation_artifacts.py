"""Malformed CI artifacts fail at their owning parser, before report credit is computed."""

import json
import tempfile
import unittest
from pathlib import Path

from scripts.validation import mutation_test_report as report
from scripts.validation.mutation_diff import git
from scripts.validation.mutation_source import candidates

SOURCE = b"def answer():\n    return True\n"
# This call produced an empty-site key in PR #846's real frozen catalogue.
MODULE_CALL = b"describe_fields(SearchFilters, **_SEARCH_FILTER_TEXTS)\n"
NODE = "tests/test_example.py::test_value"


def mutation_key():
    mutants, _ = candidates("src/example.py", SOURCE)
    return mutants[0].key()


def frozen_catalogue(root, source=SOURCE):
    target = root / "src/example.py"
    target.parent.mkdir()
    target.write_bytes(source)
    git(root, "init", "-q")
    git(root, "add", "src/example.py")
    git(
        root,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.org",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "test: frozen source",
    )
    mutants, _ = candidates("src/example.py", source)
    path = root / "catalogue.json"
    report.write_catalogue(root, path, {NODE}, mutants[:1])
    return path, mutants[0].key()


def invalid_catalogues(record):
    schema = "Invalid resolved mutation catalogue"
    cases = [(value, schema) for value in (None, True, 1, "catalogue", list(record))]
    cases += [({**record, "extra": None}, schema)]
    cases += [
        ({name: value for name, value in record.items() if name != missing}, schema)
        for missing in record
    ]
    cases += [
        ({**record, "version": version}, "Invalid resolved catalogue version")
        for version in (None, 0, 2, True, 1.0, "1")
    ]
    cases += [
        ({**record, "tests": None}, "Changed tests must be a list"),
        ({**record, "tests": NODE}, "Changed tests must be a list"),
        ({**record, "tests": [NODE, 1]}, "Changed tests must contain strings"),
        ({**record, "tests": [NODE, NODE]}, "Duplicate changed test in resolved catalogue"),
        ({**record, "mutants": None}, "Resolved mutants must be a list"),
        ({**record, "mutants": {}}, "Resolved mutants must be a list"),
        (
            {**record, "mutants": record["mutants"] * 2},
            "Duplicate resolved mutation key",
        ),
    ]
    return cases


def invalid_keys(key):
    schema = "Invalid resolved mutation key"
    cases = [(value, schema) for value in (None, True, 1, "key", list(key))]
    cases += [({**key, "extra": "field"}, schema)]
    cases += [
        ({name: value for name, value in key.items() if name != missing}, schema) for missing in key
    ]
    cases += [
        ({**key, "file": value}, "Mutation key fields must be nonempty strings")
        for value in ("", None, True, 1, ["value"])
    ]
    return cases


def call_row(key, domain, nodes):
    return {
        **key,
        "outcome": "KILLED",
        "test_kills": {domain: nodes},
        "test_results": {domain: {"outcome": "KILLED", "phase": "call", "kill_nodes": nodes}},
    }


def invalid_owners(key):
    row = call_row(key, "unit", [NODE])
    cases = [
        ({**row, "test_kills": value}, "Per-test kill evidence must be a domain mapping")
        for value in (None, [], "unit")
    ]
    cases += [
        (call_row(key, "unknown", [NODE]), "Kill evidence has an unknown domain"),
        (
            call_row(key, "unit", ["tests/test_foreign.py::test_value"]),
            "Foreign changed-test kill credit",
        ),
    ]
    cases += [
        (call_row(key, "unit", value), message)
        for value, message in (
            (None, "Kill nodes must be a list"),
            (NODE, "Kill nodes must be a list"),
            ([NODE, 1], "Kill nodes must contain strings"),
            ([None], "Kill nodes must contain strings"),
        )
    ]
    cases += [
        ({**row, "test_results": value}, "Missing changed-test call evidence")
        for value in (None, [], "unit")
    ]
    cases += [
        (
            {**row, "test_results": {"unit": value}},
            "Changed-test kill credit requires a completed failing call",
        )
        for value in (None, [], "call")
    ]
    cases += [
        (
            {
                **row,
                "test_results": {
                    "unit": {"outcome": "KILLED", "phase": "call", "kill_nodes": value}
                },
            },
            message,
        )
        for value, message in (
            (None, "Completed call kill nodes must be a list"),
            (NODE, "Completed call kill nodes must be a list"),
            ([NODE, 1], "Completed call kill nodes must contain strings"),
        )
    ]
    return cases


class MutationArtifactParsersTest(unittest.TestCase):
    def test_frozen_catalogue_accepts_module_statement_addresses_from_its_producer(self):
        # Given real module-call key shapes, the frozen catalogue consumer accepts the
        # producer's empty module address, including its other module statement: raise.
        for source, operator in (
            (MODULE_CALL, "call:remove"),
            (b"raise RuntimeError('stop')\n", "raise:remove"),
        ):
            with self.subTest(operator=operator), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                path, key = frozen_catalogue(root, source)
                self.assertEqual(
                    (key["qualname"], key["site"], key["operator"]), ("<module>", "", operator)
                )

                self.assertEqual(report.read_catalogue(root, path), ({NODE}, [key]))

    def test_empty_module_sites_do_not_admit_named_owners_or_other_invalid_key_fields(self):
        # The empty site is a module address, not permission to accept incomplete keys.
        mutants, _ = candidates("src/example.py", MODULE_CALL)
        key = mutants[0].key()
        cases = [{**key, "site": value} for value in (None, False, 1, [], {})]
        cases += [{**key, "qualname": name} for name in ("answer", "Type", "Type.method")]
        cases += [{**key, field: ""} for field in key if field != "site"]
        for value in cases:
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as failed:
                    report.catalogue_keys([value])
                self.assertEqual(
                    str(failed.exception), "Mutation key fields must be nonempty strings"
                )

    def test_frozen_catalogue_requires_exact_schema_version_and_unique_typed_records(self):
        # Given a source-bound catalogue, when its JSON schema or member types are corrupted,
        # then the catalogue parser names the defect rather than accepting another shape.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path, key = frozen_catalogue(root)
            record = json.loads(path.read_text())
            cases = invalid_catalogues(record)
            cases += [
                ({**record, "mutants": [value]}, message) for value, message in invalid_keys(key)
            ]
            for value, message in cases:
                with self.subTest(value=value):
                    path.write_text(json.dumps(value))
                    with self.assertRaises(ValueError) as failed:
                        report.read_catalogue(root, path)
                    self.assertEqual(str(failed.exception), message)
            path.write_text(json.dumps(record))
            self.assertEqual(report.read_catalogue(root, path), ({NODE}, [key]))

    def test_native_jsonl_requires_object_outcomes_and_a_directory_only_for_resolved_keys(self):
        # Given resolved keys, when native JSONL contains a non-record or unusable outcome,
        # then intake rejects that row; valid records and an empty catalogue still work.
        key = mutation_key()
        row = {**key, "outcome": "SURVIVED", "restored": True}
        cases = [
            (value, "Native result must be an object")
            for value in (None, True, 1, "result", [], [row])
        ]
        cases += [
            ({**row, "outcome": outcome}, "Native result has an unknown outcome")
            for outcome in (None, True, 1, "UNKNOWN")
        ]
        cases += [
            ({"outcome": "INFRA"}, "Native mutation producer reported infrastructure failure"),
            (
                {**row, "outcome": "INFRA"},
                "Native mutation producer reported infrastructure failure",
            ),
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            missing = root / "missing-native"
            with self.assertRaises(ValueError) as failed:
                report.result_rows(missing, [key])
            self.assertEqual(str(failed.exception), "Missing native mutation result directory")
            self.assertEqual(report.result_rows(missing, []), [])
            path = root / "mutation.jsonl"
            for value, message in cases:
                with self.subTest(value=value):
                    path.write_text(json.dumps(value) + "\n")
                    with self.assertRaises(ValueError) as failed:
                        report.result_rows(root, [key])
                    self.assertEqual(str(failed.exception), message)
            path.write_text("\n" + json.dumps(row) + '\n{"outcome": "SUMMARY"}\n \n')
            self.assertEqual(report.result_rows(root, [key]), [row])

    def test_report_credit_requires_typed_domain_owners_and_completed_call_records(self):
        # Given an otherwise valid kill, when the owner or call-proof shape is malformed,
        # then report credit fails at that boundary; valid parameterized owners deduplicate.
        key = mutation_key()
        for row, message in invalid_owners(key):
            with self.subTest(row=row):
                with self.assertRaises(ValueError) as failed:
                    report.reports({NODE}, [row], {})
                self.assertEqual(str(failed.exception), message)
        domains = {
            "unit": NODE,
            "selftest": "selftests/test_harness.py::test_value",
            "fixture": "tests/test_contract.py::test_value",
        }
        rows = [
            call_row(key, domain, [node + "[one]", node + "[two]"])
            for domain, node in domains.items()
        ]
        tests = {
            NODE,
            "acceptance/selftests/test_harness.py::test_value",
            "acceptance/tests/test_contract.py::test_value",
        }
        self.assertEqual(
            report.reports(tests, rows, {NODE: "configuration: exact native producer contract"}),
            [
                {"outcome": "TEST_REPORT", "test": test, "kills": [key], "status": "passed"}
                for test in sorted(tests)
            ],
        )
        # An import kill has an explicit empty owner list, not a completed failing call.
        imported = {
            **key,
            "outcome": "KILLED",
            "test_kills": {"unit": []},
            "test_results": {"unit": {"outcome": "KILLED", "phase": "collection"}},
        }
        self.assertEqual(
            report.reports({NODE}, [imported], {}),
            [{"outcome": "TEST_REPORT", "test": NODE, "kills": [], "status": "failed"}],
        )

    def test_reason_json_requires_an_object_with_text_values_and_preserves_valid_reasons(self):
        # Given a complete PR reason block, when its JSON is not a mapping of text reasons,
        # then parsing rejects its type; valid exact-value reasons are returned unchanged.
        for value in (None, True, 1, "reasons"):
            with self.subTest(value=value):
                body = "<!-- mutation-test-reasons\n" + json.dumps(value) + "\n-->"
                with self.assertRaises(ValueError) as failed:
                    report.parse_reasons(body)
                self.assertEqual(str(failed.exception), "Mutation-test reasons must be an object")
        for value in (None, True, 1, [], {}):
            with self.subTest(reason=value):
                body = "<!-- mutation-test-reasons\n" + json.dumps({NODE: value}) + "\n-->"
                with self.assertRaises(ValueError) as failed:
                    report.parse_reasons(body)
                self.assertIs(type(failed.exception), ValueError)
        for reason in ("configuration", "documentation-consistency"):
            with self.subTest(reason=reason):
                body = "<!-- mutation-test-reasons\n" + json.dumps({NODE: reason}) + "\n-->"
                with self.assertRaises(ValueError) as failed:
                    report.parse_reasons(body)
                self.assertEqual(
                    str(failed.exception),
                    "Only exact-value configuration/documentation reasons qualify",
                )
        reasons = {
            NODE: "configuration: checks the exact command",
            "tests/test_docs.py::test_table": "documentation-consistency: checks the exact table",
        }
        body = (
            "PR context\n<!-- mutation-test-reasons\n" + json.dumps(reasons) + "\n-->\nMore context"
        )
        self.assertEqual(report.parse_reasons(body), reasons)
        self.assertEqual(report.parse_reasons("PR context without a reason block"), {})
